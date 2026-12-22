"""Stored files: checks on the way in, visibility on the way out (GET /files/{id}/content)."""

import hashlib
import io
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.config import get_settings
from homelab_api.core.errors import (
    ContentTooLargeError,
    ServiceUnavailableError,
    UnsupportedMediaTypeError,
)
from homelab_api.core.visibility import Visibility
from homelab_api.main import app
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.files import service as files
from homelab_api.modules.files.clients import ObjectStore, get_object_store
from homelab_api.modules.files.models import File, FilePurpose
from homelab_api.modules.sharing import service as sharing
from homelab_api.modules.users.models import Role
from tests.conftest import Account, BrokenObjectStore, MakeUser, bearer, login

PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"


def ctx(account: Account) -> AuthContext:
    now = datetime.now(UTC)
    return AuthContext(
        session_id=uuid.uuid4(),
        user_id=account.user.id,
        family_id=account.user.family_id,
        role=account.user.role,
        session_created_at=now,
        expires_at=now,
    )


def photo(size: tuple[int, int] = (2000, 1000), fmt: str = "JPEG", exif: bool = True) -> bytes:
    """A phone-like photo: landscape pixels, EXIF says rotate 90°, plus a GPS tag."""
    image = Image.new("RGB", size, (200, 30, 30))
    out = io.BytesIO()
    if exif:
        data = Image.Exif()
        data[0x0112] = 6  # Orientation: rotate 90° clockwise to display
        data[0x8825] = {1: "N", 2: (14.0, 37.0, 0.0)}  # GPS
        image.save(out, format=fmt, exif=data)
    else:
        image.save(out, format=fmt)
    return out.getvalue()


class TrackingStore(ObjectStore):
    """The real store, remembering every key written so the test can clean up."""

    def __init__(self) -> None:
        super().__init__()
        self.keys: list[str] = []

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.keys.append(key)
        await super().put(key, data, content_type)


@pytest.fixture
async def store() -> AsyncIterator[TrackingStore]:
    s = TrackingStore()
    yield s
    for key in s.keys:
        await s.delete(key)
    await s.close()


async def _download(client: AsyncClient, account: Account, file_id: uuid.UUID):
    return await client.get(
        f"/api/v1/files/{file_id}/content", headers=bearer(await login(client, account))
    )


async def test_owner_downloads_a_private_document(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user(Role.ADULT)
    row = await files.store(
        db, store, ctx(owner), data=PDF, filename="Póliza seguro.pdf", purpose=FilePurpose.DOCUMENT
    )

    response = await _download(client, owner, row.id)

    assert response.status_code == 200
    assert response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-length"] == str(len(PDF))
    assert response.headers["etag"] == f'"{hashlib.sha256(PDF).hexdigest()}"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "immutable" in response.headers["cache-control"]
    assert response.headers["content-disposition"] == (
        "inline; filename=\"P?liza seguro.pdf\"; filename*=UTF-8''P%C3%B3liza%20seguro.pdf"
    )
    assert row.visibility == Visibility.PRIVATE
    assert row.storage_key == f"{owner.user.family_id}/{row.id}"


async def test_private_files_are_404_for_everyone_else(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user(Role.ADULT)
    admin = await make_user(Role.ADMIN, family=owner.user.family_id)
    stranger = await make_user(Role.ADMIN)
    row = await files.store(
        db, store, ctx(owner), data=PDF, filename=None, purpose=FilePurpose.DOCUMENT
    )

    for account in (admin, stranger):
        response = await _download(client, account, row.id)
        assert response.status_code == 404
        assert response.json()["detail"] == "File not found."
    assert (await _download(client, owner, uuid.uuid4())).status_code == 404


async def test_family_and_shared_visibility(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user(Role.ADULT)
    adult = await make_user(Role.ADULT, family=owner.user.family_id)
    guest = await make_user(Role.GUEST, family=owner.user.family_id)
    family_doc = await files.store(
        db,
        store,
        ctx(owner),
        data=PDF,
        filename="a.pdf",
        purpose=FilePurpose.DOCUMENT,
        visibility=Visibility.FAMILY,
    )
    shared_doc = await files.store(
        db,
        store,
        ctx(owner),
        data=PDF,
        filename="b.pdf",
        purpose=FilePurpose.DOCUMENT,
        visibility=Visibility.SHARED,
    )
    await sharing.set_shares(db, ctx(owner), shared_doc, [guest.user.id])
    await db.commit()

    assert (await _download(client, adult, family_doc.id)).status_code == 200
    assert (await _download(client, guest, family_doc.id)).status_code == 404
    assert (await _download(client, guest, shared_doc.id)).status_code == 200
    assert (await _download(client, adult, shared_doc.id)).status_code == 404


async def test_avatar_is_upright_small_webp_without_metadata(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user(Role.CHILD)
    guest = await make_user(Role.GUEST, family=owner.user.family_id)
    stranger = await make_user(Role.ADULT)
    row = await files.store(
        db, store, ctx(owner), data=photo(), filename="me.jpg", purpose=FilePurpose.AVATAR
    )

    response = await _download(client, guest, row.id)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    image = Image.open(io.BytesIO(response.content))
    assert image.format == "WEBP"
    assert image.size == (256, 512)  # rotated upright, then shrunk to fit 512 px
    assert not image.getexif()
    assert (await _download(client, stranger, row.id)).status_code == 404


@pytest.mark.parametrize(
    ("data", "purpose", "code"),
    [
        (b"just some text, not a file type", FilePurpose.DOCUMENT, "UNSUPPORTED_FILE_TYPE"),
        (
            b'<svg xmlns="http://www.w3.org/2000/svg"></svg>',
            FilePurpose.AVATAR,
            "UNSUPPORTED_FILE_TYPE",
        ),
        (PDF, FilePurpose.AVATAR, "UNSUPPORTED_FILE_TYPE"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, FilePurpose.AVATAR, "INVALID_IMAGE"),
    ],
)
async def test_content_is_sniffed_not_trusted(
    make_user: MakeUser,
    db: AsyncSession,
    store: TrackingStore,
    data: bytes,
    purpose: FilePurpose,
    code: str,
) -> None:
    owner = await make_user()
    with pytest.raises(UnsupportedMediaTypeError) as err:
        await files.store(db, store, ctx(owner), data=data, filename="x.png", purpose=purpose)
    assert err.value.code == code
    assert store.keys == []


async def test_too_large_is_refused(
    make_user: MakeUser, db: AsyncSession, store: TrackingStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "max_upload_bytes", 32)
    owner = await make_user()
    with pytest.raises(ContentTooLargeError):
        await files.store(
            db, store, ctx(owner), data=PDF, filename=None, purpose=FilePurpose.DOCUMENT
        )
    assert store.keys == []


async def test_file_name_is_sanitised(
    make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user()
    row = await files.store(
        db,
        store,
        ctx(owner),
        data=PDF,
        filename="..\\..//etc/pass\r\nwd.pdf",
        purpose=FilePurpose.DOCUMENT,
    )
    assert row.original_name == "passwd.pdf"


async def test_delete_removes_row_shares_and_object(
    make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user()
    other = await make_user(Role.ADULT, family=owner.user.family_id)
    row = await files.store(
        db,
        store,
        ctx(owner),
        data=PDF,
        filename=None,
        purpose=FilePurpose.DOCUMENT,
        visibility=Visibility.SHARED,
    )
    await sharing.set_shares(db, ctx(owner), row, [other.user.id])
    await db.commit()
    file_id, key = row.id, row.storage_key

    await files.delete(db, store, row)

    assert await db.scalar(select(File).where(File.id == file_id)) is None
    assert await sharing.shared_user_ids(db, row) == []
    assert not await store.exists(key)


async def test_failed_row_insert_removes_the_object(
    make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user()
    ghost = ctx(owner).model_copy(update={"user_id": uuid.uuid4()})  # violates owner FK

    with pytest.raises(Exception, match="ForeignKeyViolation|foreign key"):
        await files.store(db, store, ghost, data=PDF, filename=None, purpose=FilePurpose.DOCUMENT)

    assert len(store.keys) == 1
    assert not await store.exists(store.keys[0])


async def test_storage_down(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: TrackingStore
) -> None:
    owner = await make_user()
    row = await files.store(
        db, store, ctx(owner), data=PDF, filename=None, purpose=FilePurpose.DOCUMENT
    )
    with pytest.raises(ServiceUnavailableError):
        await files.store(
            db,
            BrokenObjectStore(),  # type: ignore[arg-type]
            ctx(owner),
            data=PDF,
            filename=None,
            purpose=FilePurpose.DOCUMENT,
        )

    app.dependency_overrides[get_object_store] = BrokenObjectStore
    response = await _download(client, owner, row.id)
    assert response.status_code == 503
    assert response.json()["detail"] == "File storage is unreachable. Try again later."


async def test_download_validation_and_auth(client: AsyncClient, make_user: MakeUser) -> None:
    owner = await make_user()
    token = await login(client, owner)
    assert (
        await client.get("/api/v1/files/nope/content", headers=bearer(token))
    ).status_code == 422
    assert (await client.get(f"/api/v1/files/{uuid.uuid4()}/content")).status_code == 401
