# Developing web applications with Edva and Edvin

## Recommendation

Build each web application as its own Edva package, with Edvin as a dependency.
Keep Edvin responsible for HTTP parsing, routing, connections, static files, and
worker processes. Put application handlers, data access, and UI code in the
application package. Add optional web-framework conveniences on top of Edvin's
server rather than building a second HTTP runtime.

A separate framework package may eventually be useful if it needs its own
release cycle or strong conventions. It should depend on Edvin and reuse its
runtime. Edva's standard library should remain a home for general-purpose
networking and data utilities, not application-specific web conventions.

## How to build an application today

1. Create an Edva package for the application and add Edvin as a dependency.
   For sibling directories, `edva add edvin --path ../edvin` records the path
   dependency in the application's `edva.ccl`.
2. Define request handlers in the application's `src/main.dva`, importing
   Edvin modules such as `@edvin/handler`, `@edvin/http`, and `@edvin/router`.
3. Create a handler registry and register each callback under a stable name.
   Edvin's `src/main.dva` demonstrates `handler::registry_new`,
   `handler::register_fast`, and `process_workers::run`.
4. Configure routes in `edvin.ccl`, mapping each route's `handler` name to a
   registered callback and choosing `mode = fast` or `mode = blocking`.
5. Build and run the application's executable. The stock `edvin` executable
   only registers its example handlers; a configuration file cannot load new
   application callbacks into it.

A fast handler receives the request head and route parameters and can return a
response immediately. The example greeting handler in `src/main.dva` shows
this pattern. A blocking handler receives an owned request including the body.
Static GET/HEAD requests can fall through to Edvin's configured site root.

## Current constraints for application authors

- Fast handlers do not receive request bodies. Their streaming outcome is
  declared in `src/handler.dva`, but `src/worker.dva` currently responds with
  HTTP 501 for it.
- Blocking handlers receive bodies, but Edvin forks a bounded subprocess for
  each invocation. This is useful for isolating blocking work, but it is an
  expensive default for routine application requests. Blocking handlers also
  cannot return file or streaming response bodies today.
- Handler names must be registered in compiled Edva code and matched by the
  CCL route configuration. Application startup currently requires adapting
  the bootstrapping code in Edvin's `src/main.dva`.
- With multiple workers, mutable application memory is private to each worker
  process. Shared sessions or other cross-worker state need external storage
  or explicit IPC.

## Suggested development path

1. Add a small public application-startup API to Edvin: load configuration,
   accept a handler registry, and run workers. Keep the lower-level modules
   available for applications that need them.
2. Improve request-body handling so ordinary dynamic routes can consume
   bounded bodies without paying for a subprocess per request. Finish or
   remove the currently advertised streaming handler path.
3. Add optional app-facing modules for common tasks: typed route definitions,
   query and body parsing, JSON responses, cookies, middleware, error handling,
   and a handler test harness. Introduce persistence and session adapters only
   when their interfaces are clear.
4. Provide a small example application package using `@edvin` imports, with
   GET and POST routes, static assets, and deployment behind a TLS reverse
   proxy. Use it to verify the public API before expanding framework features.

This keeps the dependency direction simple: **Edva language and standard
library → Edvin HTTP runtime → optional web helpers → application**.
