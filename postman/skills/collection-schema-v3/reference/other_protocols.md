# Other protocol schemas

Consult the section for the request kind being changed. Non-HTTP protocols have
different body, script, and settings shapes; structural validity does not establish
that the configured service or provider is available.

Shared [auth](http.md#auth), [body](http.md#request-body), and
[script](http.md#scripts) shapes are documented with HTTP where they apply.

- [Request kinds](#request-kinds): GraphQL, gRPC, WebSocket, Socket.IO, MQTT, MCP, Kafka, LLM
- [Messages](#messages) and [examples](#examples)

## Request kinds

`$kind` is required on these request kinds, and it is the *only* required field except on
`mcp-request`, which also requires `transport`, and `kafka-request`, which also requires `mode`
(a consumer also requires `topics` and `startPosition`). So for every other kind a half-written
request can pass structural checks without being executable. Only `*.request.yaml`
files are discovered as requests; the right fields in a differently named file
do not make it runnable. Each kind has its own settings; HTTP settings do not
apply to every protocol. Common metadata fields `id`, `name`, `description` and `order`
are available on all of them and omitted below.

### `graphql-request`

`url`, `query`, `variables` (a **string** of JSON), `headers`, `auth`, `schema`,
`scripts`, `examples`, `settings`.

There is **no `queryParams`** — put query-string parameters in the `url`.

`settings`: `disabledSystemHeaders`.

`scripts` entries have `type` `beforeQuery` or `afterResponse` on a GraphQL
request.

`schema` is one shape chosen by `source`:

```yaml
schema: {source: none}
```
```yaml
schema: {source: auto}
```
```yaml
schema:
  source: file
  location: ./schema.graphql
```
```yaml
schema:
  source: api
  apiId: <id>
  versionId: <id>          # releaseId optional
```
```yaml
schema:
  source: specification
  specificationId: <id>
```

### `grpc-request`

`url`, `methodPath` (e.g. `helloworld.Greeter/SayHello`), `methodDescriptor` (an inline
proto definition), `message` (`{content}`), `metadata` (per-call headers as
`{key, value}` array entries), `auth`, `schema`, `scripts`, `examples`, `settings`.

`settings`: `secureConnection`, `strictSSL`, `serverNameOverride`,
`maxResponseMessageSize`, `includeDefaultFields`, `connectionTimeout`.

`scripts` entries have `type` `beforeInvoke`, `onIncomingMessage` (runs for each
message the server sends) or `afterResponse` on a gRPC request.

### `websocket-request`

`url`, `headers`, `queryParams`, `messages`, `examples`, `settings`.

`messages` and `examples` are **strings** — relative paths to directories, not arrays.
An array fails with `Invalid input: expected string, received array`.

`settings`: `handshakeTimeout`, `retryCount`, `maxPayload`, `retryDelay`, `strictSSL`.

### `socket.io-request`

`url`, `headers`, `queryParams`, `events`, `messages`, `examples`, `settings`.

```yaml
events:
  - name: chat:message
    subscribeOnConnect: true
    description: Inbound chat traffic
```

`settings`: `version` (the **strings** `'2'`, `'3'`, `'4'`), `path`,
`handshakeTimeout`, `retryCount`, `retryDelay`, `strictSSL`. Bare `version: 4` is
rejected — `Invalid option: expected one of "2"|"3"|"4" (path: /settings/version)`.

### `mqtt-request`

`url`, `clientId`, `version`, `topics`, `lastWill`, `properties`, `auth`, `messages`,
`examples`, `settings`.

`version` is a **number**, either `4` or `5`, and it sits at the top level rather than
in `settings`. Do not quote it — that is the opposite of `socket.io-request`, whose
`settings.version` is the string `'2'`, `'3'` or `'4'`.

```yaml
topics:
  - name: sensors/+/temp
    qos: 1                 # a number: 0, 1 or 2
    subscribe: true
lastWill:
  topic: status/client
  payload: offline
  type: text
  qos: 0
  retain: true
```

`properties`: `sessionExpiryInterval`, `receiveMaximum`, `maximumPacketSize`,
`requestResponseInformation`, `userProperties`.

`settings`: `cleanSession`, `keepAlive`, `autoReconnect`, `connectionTimeout`,
`strictSSL`.

### `mcp-request`

Requires `$kind` **and** `transport`, which selects the legal keys. Common to both:
`message`, `auth`, `scripts`.

`scripts` entries have `type` `beforeConnect`, `afterConnect`, `afterResponse` or
`afterDisconnect`; a collection or folder definition prefixes them `mcp:`
(`mcp:beforeConnect`, …).

| `transport` | Its keys | `settings` |
|---|---|---|
| `stdio` | `command`, `env` (a map, or `{key, value}` array entries) | `version`, `requestTimeout` |
| `sse` | `url`, `headers` | `version`, `requestTimeout`, `strictSSL`, `sessionTimeout` |

There are no other transports. A key from the other transport, such as `url` on a
`stdio` request, is dropped on read. `settings.version` is `auto`, `legacy` or
`2026-07-28`. `message` is a JSON-RPC envelope as a **string**; `{{variables}}`
interpolate inside it.

Script behaviour, verified on CLI 1.93.1 (the `postman:mcp-testing` skill covers writing the tests):

- `afterResponse` runs for `tools/call`, `prompts/get` and `resources/read` only. It does **not** run
  for `tools/list`, `prompts/list` or `resources/list`; assert on those in `afterConnect`.
- A tool failure is `pm.response.result.isError: true`. An unknown prompt or resource is a protocol
  failure instead: `pm.response.error` is `{kind: "protocol", code, message}` and there is no `result`.
- `afterConnect` also sees the resolved `env` in `pm.request`, credentials included. Do not log it.
- Lint does not check a script's `type` and reports no unknown field on an `mcp-request`.
- `postman collection run` refuses a stdio request unless given `--allow-stdio`, and cannot read
  Postman Vault references; supply real values through an environment file kept out of git.

```yaml
$kind: mcp-request
transport: stdio           # command + env; no url
command: uvx some-mcp-server
env:
  - key: API_KEY
    value: '{{KEY}}'
message: |-
  {"method": "tools/call", "params": {"name": "do_thing", "arguments": {}}}
order: 1000
```

```yaml
$kind: mcp-request
transport: sse             # url + headers; no command
url: https://mcp.example.com/sse
headers:
  - key: Authorization
    value: 'Bearer {{KEY}}'
message: |-
  {"method": "tools/list"}
```

### `kafka-request`

Requires `$kind` **and** `mode`, `producer` or `consumer`, which selects the legal keys. Common to
both: `url`, `auth`, `settings`, `schema`, `messages`, `scripts`.

- `url` is an **array** of bootstrap servers, not a string.
- `settings`: `secureConnection`, `strictSSL`, `compression` (`gzip`, `lz4`, `none`, `snappy`, `zstd`).
- `messages` is a path to a directory of `kafka-message` files (see [Messages](#messages)).
- `schema` binds records to an API specification or a Schema Registry.

| `mode` | Its keys |
|---|---|
| `producer` | `acknowledgements`: `all`, `leader` or `none` |
| `consumer` | `topics` (**required**): `[{name, disabled, description, schema, partitions, startOffset, endOffset}]`, where a leading `^` in `name` makes it a regex; `startPosition` (**required**): `{type: beginning}`, `{type: end}` or `{type: timestamp, timestamp}`; `stopAfter`: `maxRecords`, `maxDurationMs`, `idleMs`, `endPosition` |

Offsets are decimal **strings**. `scripts` entries have `type` `beforeProduce` or `afterProduce` on a
producer, and `beforeConsume`, `onIncomingMessage` or `afterConsume` on a consumer.

```yaml
$kind: kafka-request
mode: consumer
url:
  - 127.0.0.1:9092
topics:
  - name: orders
startPosition:
  type: beginning
stopAfter:
  maxRecords: 1
  idleMs: 8000
scripts:
  - type: onIncomingMessage
    code: |-
      pm.test('has an id', () => pm.expect(pm.message.value.id).to.exist);
order: 1000
```

Lint (CLI 1.93.1) reports a missing `mode`, a consumer without `topics` or `startPosition`, and a
non-array `url` (`FMT015`). It reports no unknown field and does not check a script's `type`.

Behaviour of `postman collection run` against a local broker (CLI 1.93.1):

- `afterProduce`: `pm.response` is `{topic, partition, offset, key, value, error}`; `offset` is a string.
- `onIncomingMessage`: read `pm.message` (`{topic, partition, offset, timestamp, key, value, headers}`);
  `pm.response` is undefined there.
- `afterConsume`: `pm.response.reason` says why the consume ended (for example `maxRecords`) and
  `pm.response.messages.members` lists the records received.
- A producer request sends **one** message per run, even when its `messages` directory holds several
  files: use one producer request per message.
- With `acknowledgements: none` the reported `offset` is `"-1001"`. An explicit message `timestamp`
  is not applied. A tombstone (no `value`) reaches scripts with `value` undefined.
- Give a consumer `idleMs` of 8000 or more, or it can end before the first record. Use `127.0.0.1`
  for a local broker, because the CLI tries IPv6 first. A fresh topic per run stops a run reading
  older records.

Not verified: `schema` bindings, `auth` and `secureConnection`.

### `llm-request`

`url`, `config`, `userPrompts`, `systemPrompts`, `mcpConfig`, `enabledTools`,
`clientTools`, `auth`, `settings`.

`config` takes `model` and `provider`, both required free-form strings. Schema
validation does not establish that the configured provider or model is available at
run time.

Prompt entries are `{id, value, timestamp, active, contentType}`. The content
format is expressed by `contentType` (`text`, `image`, `audio`, `video`, `postman_json`,
`json`, `xml`, `html`, `binary` or `hexdump`); `type` is not a prompt-entry field.
`timestamp` is numeric, and `active` is boolean.

`mcpConfig` is a **string containing a JSON array**, not nested YAML and not
`mcp.json`'s `mcpServers` object. `clientTools`, for tools the model may call with no
MCP server behind them, is `[{id, tools: [{id}]}]`.

For example, a prompt and a stdio MCP tool configuration use different scalar
shapes within the same request:

```yaml
userPrompts:
  - id: '1'
    value: Summarise the last 10 orders
    timestamp: 1758412800000
    active: true
    contentType: text
mcpConfig: |-
  [
    {
      "name": "orders",
      "config": {"command": "uvx", "args": ["orders-mcp-server"]},
      "enabled": true,
      "disabledTools": []
    }
  ]
```

`settings`: `temperature`, `maxToken`, `maxSteps`, `topP`, `topK`, `seed`,
`presencePenalty`, `frequencyPenalty`, `repetitionPenalty`, `contextWindow`,
`streamResponse`, `streamTools`, `responseFormatJSON`. If a tool chain stops early,
distinguish a step limit from a tool or provider failure before changing `maxSteps`;
the limit also bounds execution cost and duration.

### `data-request`

`url` (a connection string), `query`, `type`, `settings`, `auth`, `visualizations`.
`type` is `postgres`, `mysql`, `redis`, `csv`, `json` or `xlsx` and selects the
`settings` shape; a draft without `type` is valid but has no `settings`. There is no
`scripts`.

## Messages

A `messages` directory holds `*.message.yaml` files. Each kind has different required
fields; a valid WebSocket message is not automatically a valid MQTT message.

```yaml
$kind: websocket-message      # requires content + contentType
content: '{"op":"subscribe"}'
contentType: json             # text | json | xml | html | hex | base64
```

```yaml
$kind: socket.io-message      # requires eventName + at least one args entry
                              # arg contentType: text | json | hex | base64
eventName: chat:message
acknowledgement: true
args:
  - content: '{"text":"hi"}'
    contentType: json
```

```yaml
$kind: mqtt-message           # requires content + contentType + topic
topic: sensors/1/temp
content: '21.5'
contentType: text             # text | json | hex | base64
qos: 1
retain: false
```

```yaml
$kind: kafka-message          # requires topic
topic: orders
key:
  contentType: text           # text | json | hex | base64
  content: order-1
value:                        # omit value for a tombstone
  contentType: json
  content: '{"id": 1}'
```

Lint reports a missing `topic` as `FMT016`, and a `key` or `value` that has no `content`
or a `contentType` outside that list. Unlike a `kafka-request`, a `kafka-message` gets
`FMT207` for an unknown field. A message has no `description` field, so a `description`
gets `FMT207` too.

## Examples

Examples live in `.resources/<request-name>.resources/examples/*.example.yaml`, with
`$kind` matching the request's protocol — `graphql-example`,
`grpc-example`, `websocket-example`, `socket.io-example`, `mqtt-example`. Every example
kind requires `response`. A `graphql-example` response requires `events`, and a
`grpc-example` response requires `code` and `messages`. Kafka, MCP, LLM and data
requests have no example kind. An `*-example` kind is rejected in a `*.request.yaml`,
and a `*-request` kind is rejected in a `*.example.yaml`.
