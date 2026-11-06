# Web Application Development Guide (`@edvin`)

Edvin provides a unified web framework API in `src/edvin.dva` (`#use @edvin` or `#use(import) @edvin`) built directly on top of its `io_uring` + `SO_REUSEPORT` HTTP/1.1 engine and per-request arena allocator.

---

## 1. Project Setup

Initialize a new Edva package and add `edvin` as a dependency:

```bash
edva pkg init my_app
edva pkg add edvin --path ../edvin my_app
```

This generates `my_app/edva.ccl`:

```ccl
name = my_app
version = 0.1.0
edva = 1.4.2

dependencies =
  edvin =
    path = ../edvin
```

Import `@edvin` in `src/main.dva` (either qualified via `#use @edvin` or unqualified via `#use(import) @edvin`).

---

## 2. Application Lifecycle & Routing

Create an `App` instance with `app(address, port)`, register routes, optionally configure a static file directory, and start the multi-worker server with `serve(app, num_workers)`:

```dva
#use str
#use(import) @edvin

a = app("0.0.0.0", 8080)

get(a, "/", home_handler)
get(a, "/users/:id", get_user)
post(a, "/items", create_item)
put(a, "/items/:id", update_item)
delete(a, "/items/:id", delete_item)
patch(a, "/items/:id", patch_item)

// Optional: serve static files from ./public when no route matches
static_dir(a, "./public")

// Start 4 worker processes sharing port 8080 via SO_REUSEPORT
serve(a, 4)
```

### Routing API

| Function | Signature | Description |
| :--- | :--- | :--- |
| `app` | `String, Int => App` | Creates an `App` bound to `address:port` with default server limits. |
| `get` | `App, String, AppHandler => App` | Registers a fast `GET` route handler. |
| `post` | `App, String, AppHandler => App` | Registers a fast `POST` route handler. |
| `put` | `App, String, AppHandler => App` | Registers a fast `PUT` route handler. |
| `delete` | `App, String, AppHandler => App` | Registers a fast `DELETE` route handler. |
| `patch` | `App, String, AppHandler => App` | Registers a fast `PATCH` route handler. |
| `ws` | `App, String, (String => < String | >) => App` | Registers an RFC 6455 WebSocket route handler (`101 Switching Protocols` + frame loop). |
| `get_blocking` | `App, String, BlockingHandler => App` | Registers an isolated subprocess `GET` handler for blocking I/O or heavy CPU work. |
| `post_blocking` | `App, String, BlockingHandler => App` | Registers an isolated subprocess `POST` handler for blocking I/O or heavy CPU work. |
| `static_dir` | `App, String => App` | Sets the sandboxed static asset directory (`openat2` + `RESOLVE_BENEATH`). |
| `serve` | `App, Int => Int` | Verifies port availability and launches `n` supervised worker processes. |
| `to_server` | `App, Int => < server::Server | String >` | Builds an in-process `server::Server` instance (useful for integration tests). |

### Route Patterns
- Static segments (`/users/profile`) take precedence over parameterized segments (`/users/:id`).
- `:param` captures a path segment and automatically percent-decodes it (rejecting invalid `%XX` sequences or embedded `NUL` bytes).
- Ambiguous route patterns with the same shape (e.g. `/users/:id` and `/users/:user_id` for the same HTTP method) are rejected.

### Server Limits & Timeouts (`a.limits`)
Any field on `a.limits` can be modified directly before calling `serve` or `to_server`:
```dva
a.limits.keep_alive_idle_timeout = 60
a.limits.max_body_size = 0x2000000
```
- `max_req_line: Int` (default `8192`) — Maximum request line size in bytes.
- `max_headers_size: Int` (default `32768`) — Maximum total HTTP headers size in bytes.
- `max_headers_count: Int` (default `100`) — Maximum number of headers per request.
- `max_body_size: Int` (default `16777216`) — Maximum request body size in bytes (`16 MB`).
- `keep_alive_idle_timeout: Int` (default `30`) — Idle keep-alive timeout in seconds.
- `time_to_complete_headers: Int` (default `10`) — Deadline to receive complete request headers in seconds.
- `body_no_progress_timeout: Int` (default `30`) — Timeout when reading a request body makes no progress in seconds.
- `blocking_handler_deadline: Int` (default `30`) — Timeout for `get_blocking` / `post_blocking` handlers in seconds.
- `requests_per_connection: Int` (default `100000`) — Maximum keep-alive requests per TCP connection.

---

## 3. Handlers & Error Propagation (`--!`)

An `AppHandler` has the signature:

```dva
RequestContext => < Response | HttpError >
```

All fallible request extractors return `< T | HttpError >`. Using Edva's postfix error propagation operator `--!`, any missing parameter, invalid integer, missing authentication token, or malformed JSON body automatically short-circuits the handler and returns the corresponding HTTP error response (`400`, `401`, `422`, etc.):

```dva
create_item: RequestContext => < Response | HttpError >
create_item = ctx =>
   tok   = bearer_token(ctx)--!
   doc   = json_body(ctx)--!
   title = json_str(doc, "title")--!
   qty   = json_int(doc, "qty")--!
   qty !> 0 | --| <- err_unprocessable("qty must be > 0") +>
   out = "
      {
         \"created\": \"${title}\",
         \"qty\": ${qty}
      }
      "
   <+ created_json(out) ->
```

---

## 4. Typed Request Extractors

### Path Parameters
- `param_opt: RequestContext, String => < String | >` — Optional path parameter.
- `param: RequestContext, String => < String | HttpError >` — Required path parameter (`400 Bad Request` if missing).
- `param_int: RequestContext, String => < Int | HttpError >` — Parses a signed decimal integer path parameter (`400 Bad Request` if missing or non-integer).

### Query String Parameters
Query strings (`?k1=v1&k2=v2`) are decoded with form-decoding (`+` to space and `%XX` percent-decoding):
- `query_opt: RequestContext, String => < String | >` — Optional query parameter.
- `query: RequestContext, String => < String | HttpError >` — Required query parameter (`400 Bad Request` if missing or malformed).
- `query_int: RequestContext, String => < Int | HttpError >` — Signed integer query parameter (`400 Bad Request` if missing or non-integer).
- `query_params: RequestContext => < RouteParams | HttpError >` — All parsed query key-value pairs.

### Headers, Bearer Tokens, Cookies & WebSocket Upgrade
Header lookups are case-insensitive and zero-copy against the connection's ring buffer:
- `header_opt: RequestContext, String => < String | >` — Optional request header.
- `header: RequestContext, String => < String | HttpError >` — Required request header (`400 Bad Request` if missing).
- `bearer_token: RequestContext => < String | HttpError >` — Extracts `<token>` from `Authorization: Bearer <token>` (`401 Unauthorized` if missing or invalid scheme).
- `cookie_opt: RequestContext, String => < String | >` — Extracts a named cookie from the `Cookie` header.
- `cookie: RequestContext, String => < String | HttpError >` — Required cookie (`401 Unauthorized` if missing).
- `signed_cookie_opt: RequestContext, String, String => < String | >` — Verifies (`crypto::hmac_sha256_bytes` + `crypto::ct_eq`) and extracts an HMAC-SHA256 signed cookie (`(ctx, secret, name)`).
- `signed_cookie: RequestContext, String, String => < String | HttpError >` — Required HMAC-SHA256 signed cookie (`401 Unauthorized` if missing or signature is tampered).
- `encrypted_cookie_opt: RequestContext, String, String => < String | >` — Decrypts and authenticates (`crypto::aead_open` with `name` bound as AAD) a ChaCha20-Poly1305 encrypted cookie (`(ctx, key_32_bytes, name)`).
- `encrypted_cookie: RequestContext, String, String => < String | HttpError >` — Required ChaCha20-Poly1305 encrypted cookie (`401 Unauthorized` if missing or authentication tag fails).
- `upgrade_websocket: RequestContext, String => < Response | HttpError >` — Validates `Upgrade: websocket` and `Sec-WebSocket-Key`, computes `Sec-WebSocket-Accept` (`crypto::websocket_accept_key`), and returns a `101 Switching Protocols` response (with optional `Sec-WebSocket-Protocol` if `protocol != ""`).

### Request Bodies (JSON & Form URL-Encoded)
The bounded request body is available directly on `ctx.body: String` in fast handlers:
- `decode_json: #! T: Type, RequestContext => < T | HttpError >` — Decodes `ctx.body` directly into a typed Edva record `T` using compile-time `#!` structural introspection (`400 Bad Request` on empty/malformed JSON, `422 Unprocessable Entity` on missing/mismatched fields).
- `json_body: RequestContext => < json::Value | HttpError >` — Parses `ctx.body` using `std/json` (`400 Bad Request` if empty or invalid JSON).
- `json_field: json::Value, String => < json::Value | HttpError >` — Looks up a key on a JSON object (`422 Unprocessable Entity` if not an object or field is missing).
- `json_str: json::Value, String => < String | HttpError >` — Extracts a string field (`422` on missing/wrong type).
- `json_int: json::Value, String => < Int | HttpError >` — Extracts an exact integer field (`422` on missing/wrong type).
- `json_num: json::Value, String => < Float | HttpError >` — Extracts a floating-point number field (`422` on missing/wrong type).
- `json_bool: json::Value, String => < <> | HttpError >` — Extracts a boolean `Flag` field (`422` on missing/wrong type).
- `form_body: RequestContext => < RouteParams | HttpError >` — Parses an `application/x-www-form-urlencoded` request body (`400 Bad Request` if malformed). Use `get_param(params, "field")` to read fields.

---

## 5. Responses, Cookies & Error Constructors

### Response Constructors
| Function | Signature | Status & Content-Type |
| :--- | :--- | :--- |
| `ok_text` | `String => Response` | `200 OK` (`text/plain; charset=utf-8`) |
| `ok_html` | `String => Response` | `200 OK` (`text/html; charset=utf-8`) |
| `ok_json` | `String => Response` | `200 OK` (`application/json`) |
| `ok_json_val` | `#! T: Type, T => Response` | `200 OK` (`application/json`, serializes `val` via `json::encode`) |
| `created_json` | `String => Response` | `201 Created` (`application/json`) |
| `created_json_val` | `#! T: Type, T => Response` | `201 Created` (`application/json`, serializes `val` via `json::encode`) |
| `ok_png` | `img::Image => Response` | `200 OK` (`image/png`, encodes `im` via `img::encode_png`) |
| `ok_qoi` | `img::Image => Response` | `200 OK` (`image/qoi`, encodes `im` via `img::encode_qoi`) |
| `no_content` | `() => Response` | `204 No Content` (empty body) |
| `redirect` | `Int, String => Response` | `301`/`302`/`303`/`307`/`308` with `Location` header |

### Response Modifiers (Pipeable with `$>`)
```dva
res = ok_json("{\"ok\":true}")
   $> with_status(201)
   $> with_header("X-Request-Id", "req-01")
   $> with_cookie("sid", "abc123", "Path=/; HttpOnly; SameSite=Lax")
```
- `with_status: Response, Int => Response`
- `with_header: Response, String, String => Response`
- `with_cookie: Response, String, String, String => Response`
- `with_signed_cookie: Response, String, String, String, String => Response` — Signs `name=value` with HMAC-SHA256 (`(res, secret, name, value, attrs)`) and sets `name=value.<base64url_mac>`.
- `with_encrypted_cookie: Response, String, String, String, String => Response` — Seals `value` with ChaCha20-Poly1305 AEAD using a fresh 12-byte CSPRNG nonce and `name` as AAD (`(res, key_32_bytes, name, value, attrs)`).

### Error Constructors (`HttpError`)
- `err_bad_request: String => HttpError` (`400 Bad Request`)
- `err_unauthorized: String => HttpError` (`401 Unauthorized`)
- `err_forbidden: String => HttpError` (`403 Forbidden`)
- `err_not_found: String => HttpError` (`404 Not Found`)
- `err_unprocessable: String => HttpError` (`422 Unprocessable Entity`)
- `err_internal: String => HttpError` (`500 Internal Server Error`)

---

## 6. Composable Middleware

Route registration functions (`get`, `post`, `put`, `delete`, `patch`) accept either a bare `AppHandler` or a tuple record `(mw1, mw2, ..., handler)` chaining any number of `Middleware` functions (`AppHandler => AppHandler`) before the final handler:

- `with_security_headers: Middleware` — Appends `X-Content-Type-Options: nosniff` and `X-Frame-Options: DENY`.
- `with_cors: String => Middleware` — Appends `Access-Control-Allow-Origin`, `Access-Control-Allow-Methods`, and `Access-Control-Allow-Headers` to successful responses.
- `with_bearer_auth: (String => <>) => Middleware` — Extracts and validates `Authorization: Bearer <token>` using the predicate before calling the inner handler, returning `401 Unauthorized` on failure.
- `with_bearer_token: String => Middleware` — Constant-time static bearer token authentication (`crypto::ct_eq(tok, expected_token)`), returning `401 Unauthorized` on mismatch.
- `with_hmac_sha256: String, String => Middleware` — Constant-time HMAC-SHA256 webhook signature verification (`(secret, header_name)`, e.g. `X-Hub-Signature-256: sha256=<hex>` or raw hex over `ctx.body`), returning `401 Unauthorized` on missing or invalid signatures.

```dva
check_token: String => <>
check_token = tok => tok == "my_secret_token"

get(a, "/", (with_security_headers, home_handler))
get(a, "/users/:id", (with_security_headers, with_cors("*"), get_user))
post(a, "/items", (with_bearer_auth(check_token), create_item))

// Or using a trailing $ indented block:
get(a, "/users/:id") $
   with_security_headers
   with_cors("*")
   get_user
```

---

## 7. Pug Templating & Safe HTML Rendering

The renderer is the framework-independent [`std/pug`](../../edva/std/pug/README.md)
module. It renders strings and JSON contexts without file-system or HTTP dependencies.
Edvin’s facade adds response helpers and file loading, and maps renderer `PugError`
values to its `HttpError` type.

### Pug Template Functions

| Function | Signature | Description |
| :--- | :--- | :--- |
| `pug` | `String => String` | Renders a Pug template string into HTML. |
| `ok_pug` | `String => Response` | Renders a Pug template and returns `200 OK` (`text/html; charset=utf-8`). |
| `pug_with` | `#! T: Type, String, T => String` | Renders a Pug template with any Edva record or `json::Value` context (`#{var}`, `if`, `each`). |
| `ok_pug_with` | `#! T: Type, String, T => Response` | Renders a Pug template with any Edva record or `json::Value` context and returns `200 OK` HTML. |
| `pug_json` | `String, String => < String | HttpError >` | Parses a JSON context string and renders a Pug template (`500` on invalid JSON). |
| `ok_pug_json` | `String, String => < Response | HttpError >` | Parses a JSON context string and returns a `200 OK` HTML response. |
| `pug_file` | `String => < String | HttpError >` | Reads a `.pug` template file from disk and renders it to HTML. |
| `ok_pug_file` | `String => < Response | HttpError >` | Reads a `.pug` template file from disk and returns `200 OK` HTML. |
| `pug_file_with` | `#! T: Type, String, T => < String | HttpError >` | Reads a `.pug` file and renders it with a typed Edva record or `json::Value` context. |
| `ok_pug_file_with` | `#! T: Type, String, T => < Response | HttpError >` | Reads a `.pug` file and returns `200 OK` HTML with a typed context. |
| `pug_file_json` | `String, String => < String | HttpError >` | Reads a `.pug` file and renders it with a JSON string context. |
| `ok_pug_file_json` | `String, String => < Response | HttpError >` | Reads a `.pug` file with a JSON string context and returns `200 OK` HTML. |
| `escape_html` | `String => String` | Single-pass `Builder` entity escaping for `&`, `<`, `>`, `"`, and `'`. |
| `html_page` | `String, String => String` | Wraps an escaped page `<title>` and an HTML body fragment in an HTML5 document shell. |

### Supported Pug Syntax
- **Doctype**: `doctype html` $\rightarrow$ `<!DOCTYPE html>`
- **Tags & Shorthands**: Standard tags (`html`, `head`, `body`, `main`, `h1`, `p`, `ul`, `li`), implicit `div` (`#app`, `.card`), and chained `#id.class1.class2` selectors.
- **Attributes**: `a(href="/docs", target="_blank")` and boolean attributes `input(type="checkbox", checked, disabled)`. `class="..."` attributes merge automatically with `.class` shorthands.
- **Void & Self-Closing Elements**: Standard HTML5 void tags (`meta`, `img`, `input`, `br`, `hr`, `link`, etc.) and explicit `/` self-closing tags omit closing tags automatically.
- **Buffered Escaped (`=`) & Unescaped (`!=`) Content**:
  - `h1= Hello, ${raw_name}!` automatically HTML-escapes the buffered text after `=`.
  - `div!= trusted_html` emits raw unescaped HTML.
- **Inline Tag Chaining (`:`)**: `li: a(href="/") Home` $\rightarrow$ `<li><a href="/">Home</a></li>`.
- **Piped Text (`|`) & Raw Text Blocks (`.`)**:
  - `| Plain text line` appends text inside the parent block.
  - `script.` or `style.` or `p.` treats the entire indented block as raw text while preserving relative indentation.
- **Comments**: `//- unbuffered comment` (omitted from output) and `// buffered comment` (`<!-- buffered comment-->`).
- **Context Interpolation & Control Flow** (with `pug_with` / `pug_json` / `ok_pug_json`):
  - `#{user.name}` (HTML-escaped interpolation) and `!{user.bio_html}` (unescaped interpolation) with dotted path lookup.
  - `if cond`, `unless cond`, `else if cond`, `else` (supports `!cond` negation and JSON truthiness).
  - `each item in list` and `each item, idx in list` array iteration.

### Example 1: Inline Pug with Native Edva String Interpolation (`ok_pug`)
Use `=` on tags containing untrusted `${...}` values so Pug automatically HTML-escapes the output, and frame the template with `"""` so attributes don't need quote escaping:

```dva
home_handler: RequestContext => < Response | HttpError >
home_handler = ctx =>
   raw_name = query_opt(ctx, "name") |_| "World"
   <+ ok_pug("""
      doctype html
      html(lang="en")
         head
            meta(charset="utf-8")
            title Hello Web
         body
            main#app.container
               h1= Hello, ${raw_name}!
               p Powered by Edvin
      """) ->
```

### Example 2: Context-Driven Pug with Loops & Conditionals (`ok_pug_json`)
```dva
profile_handler: RequestContext => < Response | HttpError >
profile_handler = ctx =>
   tpl = """
      doctype html
      html
         body
            section.profile
               h1 #{user.name}
               if user.admin
                  span.badge Admin
               else
                  span.badge Member
               ul.skills
                  each skill, idx in skills
                     li(data-idx=idx) #{idx}: #{skill}
      """
   data = """
      {
         "user": { "name": "Ada <Lovelace>", "admin": true },
         "skills": ["Edva", "io_uring"]
      }
      """
   ok_pug_json(tpl, data)
```

---

## 8. Client-Side WebAssembly Frontend (`#use "@edvin/web"` & `wasm_script`)

Edvin includes a built-in client-side WebAssembly bridge (`src/web.dva`, imported as `@edvin/web`) and a server-side loader helper (`wasm_script`) so you can write both your backend server and your interactive browser frontend in **Edva** with zero hand-written JavaScript glue.

### How It Works
1. **Write client code in Edva** (e.g. `src/client.dva`) importing `#use(import) "@edvin/web"`.
2. **Compile to WebAssembly** using `edva -target wasm32-unknown-unknown`:
   ```bash
   mkdir -p public
   edva -target wasm32-unknown-unknown src/client.dva -o public/client.wasm
   ```
   The full Edva runtime—including string interpolation (`"Count: ${n}"`), builders, records, choices, and mutable globals (`::=`)—compiles into a compact (~12 KB) `.wasm` module.
3. **Serve & mount from Edvin** (`src/main.dva`):
   - Call `static_dir(a, "./public")` so Edvin serves `/client.wasm` with `Content-Type: application/wasm`.
   - Embed `div!= ${wasm_script("/client.wasm")}` in your Pug template (or append `wasm_script("/client.wasm")` to your HTML string).
   - On page load, `wasm_script` fetches and instantiates `/client.wasm`, wires the `@edvin/web` host bridge, executes top-level initialization statements in `client.dva`, and dispatches DOM events (`on_event`) and animation frames (`on_frame`) back into WebAssembly, automatically reclaiming temporary arena allocations across frames.

### Server-Side Loader Helper (`@edvin`)

| Function | Signature | Description |
| :--- | :--- | :--- |
| `wasm_script` | `String => String` | Returns a `<script>` tag that loads and instantiates `wasm_url` with the `@edvin/web` DOM, Event, 2D Canvas, and runtime host bridge. |

### Client-Side API Reference (`#use(import) "@edvin/web"`)

#### Console & DOM Manipulation
| Function | Signature | Description |
| :--- | :--- | :--- |
| `console_log` | `String => ()` | Logs a UTF-8 string to the browser developer console (`console.log`). |
| `set_text` | `String, String => ()` | Sets `textContent` on all elements matching `selector`. |
| `set_html` | `String, String => ()` | Sets `innerHTML` on all elements matching `selector`. |
| `set_attr` | `String, String, String => ()` | Sets attribute `name` to `value` on all elements matching `selector`. |
| `set_style` | `String, String, String => ()` | Sets inline style property `prop` to `value` on all elements matching `selector`. |
| `add_class` | `String, String => ()` | Adds CSS class `cls` to all elements matching `selector`. |
| `remove_class` | `String, String => ()` | Removes CSS class `cls` from all elements matching `selector`. |
| `toggle_class` | `String, String => Int` | Toggles CSS class `cls` on the first element matching `selector` (`1` if present, `0` if removed). |
| `get_value` | `String => String` | Reads the `.value` of the first `<input>`, `<textarea>`, or `<select>` matching `selector` into an Edva `String`. |
| `set_value` | `String, String => ()` | Sets the `.value` of all form controls matching `selector`. |

#### DOM Event Binding
| Function | Signature | Description |
| :--- | :--- | :--- |
| `on` | `String, String, Int => ()` | Listens for `event_name` (e.g. `"click"`, `"input"`, `"contextmenu"`) on `selector` and calls `#export` `on_event(id)`. |
| `on_click` | `String, Int => ()` | Shorthand for `on(selector, "click", id)`. |
| `on_input` | `String, Int => ()` | Shorthand for `on(selector, "input", id)`. |
| `mouse_x` | `() => Float` | Element-relative X coordinate of the most recent mouse/pointer event (scaled to `<canvas>` pixel width if on a canvas). |
| `mouse_y` | `() => Float` | Element-relative Y coordinate of the most recent mouse/pointer event (scaled to `<canvas>` pixel height if on a canvas). |
| `mouse_button` | `() => Int` | Mouse button (`0` = left, `1` = middle, `2` = right) of the most recent mouse event. |

#### 2D Canvas, Animation Loop & Math
| Function | Signature | Description |
| :--- | :--- | :--- |
| `canvas_clear` | `String, String => ()` | Clears a `<canvas>` matching `selector` with CSS color `color` (e.g. `"#0f172a"`). |
| `canvas_rect` | `String, Float, Float, Float, Float, String => ()` | Draws a filled rectangle `(x, y, w, h)` on `selector` with CSS fill `color`. |
| `canvas_circle` | `String, Float, Float, Float, String => ()` | Draws a filled circle `(x, y, radius)` on `selector` with CSS fill `color`. |
| `canvas_line` | `String, Float, Float, Float, Float, Float, String => ()` | Draws a line `(x1, y1)` to `(x2, y2)` with `width` and CSS stroke `color`. |
| `canvas_text` | `String, String, Float, Float, String, String => ()` | Draws `text` at `(x, y)` on `selector` with CSS `font` and `color`. |
| `canvas_put_rgba` | `String, Addr, Int, Int => ()` | Blits a `w * h * 4` RGBA byte buffer (`rgba_ptr`, e.g. `&buf`) onto a `<canvas>` matching `selector` via `putImageData`. |
| `request_frame` | `() => ()` | Schedules `requestAnimationFrame` to call `#export` `on_frame(time_ms: Float)`. |
| `now_ms` | `() => Float` | Returns `performance.now()` in milliseconds. |
| `sin` | `Float => Float` | Host `Math.sin(x)`. |
| `cos` | `Float => Float` | Host `Math.cos(x)`. |
| `sqrt` | `Float => Float` | Host `Math.sqrt(x)`. |
| `log` | `Float => Float` | Host `Math.log(x)`. |
| `ws_connect` | `String, Int, Int, Int => ()` | Opens a browser WebSocket (`path_or_url`) and dispatches `on_event(open_id / msg_id / close_id)`. |
| `ws_send` | `String => ()` | Sends a UTF-8 text message over the active browser WebSocket connection. |
| `ws_recv` | `() => String` | Returns the most recently received WebSocket text message. |
| `ws_close` | `() => ()` | Closes the active browser WebSocket connection. |

### Writing Client Callbacks & Persistent State (`#export` and `::name`)

- **Top-Level Initialization**: Any statements at the top level of `src/client.dva` execute automatically as soon as `client.wasm` finishes loading in the browser. Use top-level code to register `on_click` / `on_input` listeners, render initial DOM state, and start `request_frame!`.
- **Mutable Module State (`::name`)**: Declare module-level mutable state with the `::` prefix (e.g. `::count = 3` at top level and `count = count + 1` inside callbacks) for state that persists across events and animation frames.
- **Exported Callbacks (`#export`)**: Mark `on_event: Int => ()` and `on_frame: Float => ()` inside an `#export` block so the WebAssembly module exports them to the `@edvin/web` bridge.

### End-to-End Example

#### 1. Client WebAssembly Module (`src/client.dva`)
```dva
#use(import) "@edvin/web"

::count = 3
::speed = 1.0

update_ui: () => ()
update_ui = !=>
   set_text("#wasm-count", "${count}")
   set_text("#wasm-status", "Active particles: ${count} | Speed: ${speed}x")

#export
   on_event: Int => ()
   on_event = id =>
      id
         [1]
            count > 1 | count = count - 1
            update_ui!
         [2]
            count < 24 | count = count + 1
            update_ui!
         [3]
            count = 3
            speed = 1.0
            update_ui!
         [4]
            name = get_value("#wasm-input")
            label = ?name > 0 | name | "Edva Explorer"
            set_text("#wasm-greeting", "Hello from WebAssembly, ${label}!")

   on_frame: Float => ()
   on_frame = time_ms =>
      t = (time_ms / 1000.0) * speed
      canvas_clear("#wasm-canvas", "#0f172a")
      cx = 210.0
      cy = 110.0
      canvas_circle("#wasm-canvas", cx, cy, 10.0, "#38bdf8")

      n = count
      n @ i =>
         angle = t + (Float(i) * 6.2831853) / Float(n)
         radius = 55.0 + 18.0 * sin(t * 1.5 + Float(i))
         px = cx + cos(angle) * radius
         py = cy + sin(angle) * radius
         hue = (i * 360) / n
         canvas_line("#wasm-canvas", cx, cy, px, py, 1.5, "rgba(148, 163, 184, 0.35)")
         canvas_circle("#wasm-canvas", px, py, 8.0, "hsl(${hue}, 85%, 62%)")

      request_frame!

on_click("#btn-dec", 1)
on_click("#btn-inc", 2)
on_click("#btn-reset", 3)
on_input("#wasm-input", 4)
update_ui!
request_frame!
```

#### 2. Server Entry (`src/main.dva`)
```dva
#use(import) @edvin

home_handler: RequestContext => < Response | HttpError >
home_handler = ctx =>
   raw_name = query_opt(ctx, "name") |_| "World"
   <+ ok_pug("""
      doctype html
      html(lang="en")
         head
            meta(charset="utf-8")
            title Hello Web — Edva + Edvin + WebAssembly
            link(rel="stylesheet", href="/style.css")
         body
            main#app.container
               h1= Hello, ${raw_name}!
               input#wasm-input(type="text", placeholder="Type your name...")
               p#wasm-greeting Hello from WebAssembly, Edva Explorer!
               .controls
                  button#btn-dec -1
                  span#wasm-count.badge 3
                  button#btn-inc +1
                  button#btn-reset Reset
               p#wasm-status.muted Active particles: 3 | Speed: 1x
               canvas#wasm-canvas(width="420", height="220")
            div!= ${wasm_script("/client.wasm")}
      """) ->

a = app("0.0.0.0", 8080)
get(a, "/", (with_security_headers, home_handler))
static_dir(a, "./public")
serve(a, 2)
```

#### 3. Configure `edva.ccl` Targets & Build
Declare both your WebAssembly frontend and server binary targets in `edva.ccl`:
```ccl
name = hello_web
version = 0.1.0
edva = 1.4.2

dependencies =
  edvin =
    path = ../edvin

targets =
  client =
    src = src/client.dva
    out = public/client.wasm
    target = wasm32-unknown-unknown
    opt = -O3
    cflags =
      = -msimd128
  hello_web =
    src = src/main.dva
    out = hello_web
    opt = -O3
```

Then build everything with a single command:
```bash
edva build
./hello_web
```

---

## 9. Real-Time WebSockets (`edvin::ws` & RFC 6455 Framing)

Edvin supports full RFC 6455 WebSocket connections directly inside its `io_uring` worker loop.

### Registering a WebSocket Route (`edvin::ws`)

Use `ws(app, pattern, on_message)` to register a WebSocket endpoint. When a client connects with an HTTP/1.1 WebSocket upgrade request (`Upgrade: websocket`, `Sec-WebSocket-Key`), Edvin:
1. Validates the handshake and computes `Sec-WebSocket-Accept` (`crypto::websocket_accept_key`).
2. Sends `101 Switching Protocols` and transitions the connection slot into `WebSocket` frame mode.
3. Automatically unmasks incoming client frames (`OP_TEXT` / `OP_BINARY`), responds to `OP_PING` with `OP_PONG`, performs a clean close handshake on `OP_CLOSE`, and invokes `on_message(payload)`.
4. Whenever `on_message` returns `<+ reply +>`, Edvin encodes an unmasked `OP_TEXT` frame and submits it asynchronously via `io_uring`.

```dva
#use str
#use(import) @edvin

on_ws_message: String => < String | >
on_ws_message = msg =>
   trimmed = str::trim(msg)
   trimmed == "ping"
      | <+ "pong" +>
      | <+ "echo: " + trimmed +>

a = app("127.0.0.1", 8080)
ws(a, "/ws", on_ws_message)
serve(a, 1)
```

### Low-Level WebSocket Handshake & Frame Helpers (`@edvin`)

| Function | Signature | Description |
| :--- | :--- | :--- |
| `ws` | `App, String, (String => < String | >) => App` | Registers an RFC 6455 WebSocket route and message handler. |
| `upgrade_websocket` | `RequestContext, String => < Response | HttpError >` | Validates `Upgrade: websocket` + `Sec-WebSocket-Key` and returns a `101 Switching Protocols` response. |
| `ws_encode_text` | `String => String` | Encodes an unmasked server-to-client `OP_TEXT` (`1`) frame. |
| `ws_encode_binary` | `String => String` | Encodes an unmasked server-to-client `OP_BINARY` (`2`) frame. |
| `ws_encode_ping` | `String => String` | Encodes an unmasked `OP_PING` (`9`) frame. |
| `ws_encode_pong` | `String => String` | Encodes an unmasked `OP_PONG` (`10`) frame. |
| `ws_encode_close` | `() => String` | Encodes an unmasked `OP_CLOSE` (`8`) frame. |
| `ws_encode_client_text` | `String => String` | Encodes a masked client-to-server `OP_TEXT` (`1`) frame. |
| `ws_encode_client_close` | `() => String` | Encodes a masked client-to-server `OP_CLOSE` (`8`) frame. |
| `ws_decode_frame` | `String => < WsFrame | >` | Decodes one RFC 6455 frame (`(opcode, fin, payload, consumed)`) from a raw byte string. |

See [`examples/websocket_demo.dva`](examples/websocket_demo.dva) for a complete runnable server + client walkthrough combining `edvin::ws`, `std/kv`, and `std/img`.

---

## 10. Persistent Key-Value Storage (`std/kv`) & Dynamic Images (`std/img`)

- **Persistent Key-Value Store (`#use kv`)**: Use `std/kv` (`kv::open`, `kv::put`, `kv::get`, `kv::put_val`, `kv::get_val`, `kv::compact`) to persist state across requests and restarts with an append-only Bitcask log and CRC-32 integrity checks.
- **Dynamic PNG & QOI Image Generation (`#use img`)**: Rasterize 2D RGBA images with `img::from_fn(w, h, fn)` or `img::from_sampler(w, h, sampler)` and return them directly from any handler with `ok_png(im)` (`image/png`) or `ok_qoi(im)` (`image/qoi`).

```dva
#use img
#use(import) @edvin

badge_handler: RequestContext => < Response | HttpError >
badge_handler = ctx =>
   im = img::from_fn(64, 16, (x, y =>
      x < 20 | (30, 41, 59, 255) | (16, 185, 129, 255)
   ))
   <+ ok_png(im) ->
```

---

## 11. Multi-Worker Architecture Notes

- **Share-Nothing Workers**: When `serve(a, n)` runs with `n > 1`, each worker runs in its own OS process with an independent `io_uring` ring and memory space. In-memory globals are private to each worker process; persist shared application state in `std/kv` or an external database.
- **Per-Request Arena Reset**: Each connection resets its request arena after sending a response (or WebSocket frame), so strings, builders, and JSON values allocated inside a handler are reclaimed in $O(1)$ time with zero garbage collection pauses.
- **Fast vs. Blocking Handlers**: Use standard fast routes (`get`, `post`, `ws`, etc.) for all in-memory, JSON, HTML, and non-blocking handlers. Use `get_blocking` / `post_blocking` when a route must perform slow synchronous C FFI or blocking disk/subprocess work that would otherwise stall a worker's `io_uring` event loop.

