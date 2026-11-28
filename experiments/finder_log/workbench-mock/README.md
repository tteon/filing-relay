# Filing Relay workbench

Use Node.js 22.12 or newer.

```sh
npm ci
npm run dev -- --host 127.0.0.1 --port 8780
```

The [review screen](http://127.0.0.1:8780/) connects selected values to their source and rule checks. The [cross-filing replay](http://127.0.0.1:8780/?view=replay) compares saved NIKE and Johnson Controls responses. The [pattern comparison](http://127.0.0.1:8780/?view=patterns) shows permitted routes, observed local replays, and prior measured results for 17 patterns. These views use bundled data.

Use `npm run build` to type-check and produce the static bundle. See the [live Relate demo](../../../README.md#setup-and-run) for the Python coordinator and persistent run records.
