# ELK layout engine

`elk.bundled.js` is the unmodified browser bundle from `elkjs` 0.12.0.
Source: https://github.com/kieler/elkjs
License: Eclipse Public License 2.0 (see the [bundled license](https://github.com/franxi2953/droplogic-harness/blob/main/frontend/vendor/elkjs-LICENSE.md)).

The droplet lineage viewer loads this file only when opened. It runs entirely
in the browser; it neither sends the catalog elsewhere nor contacts a CDN.

To refresh after an intentional dependency upgrade:

```sh
npm ci
cp node_modules/elkjs/lib/elk.bundled.js frontend/vendor/elk.bundled.js
cp node_modules/elkjs/LICENSE.md frontend/vendor/elkjs-LICENSE.md
```

Update the version in `frontend/js/droplet-lineage.js` together with the bundle.
