# hal9000.salo.cloud

The HAL 9000 build guide. Astro, MDX and Pagefind; output is static files.

```bash
npm install
npm run dev        # live preview; search needs a build
npm run build      # writes dist/
npm run preview    # serves dist/
```

## Where things are

| To change | Edit |
| --- | --- |
| A chapter | `src/content/{fullsize,mini,reference}/NN-name.mdx` (the number sets the order) |
| Parts and prices | `src/data/bom.ts` |
| Diagrams | `src/components/*.astro` |
| Colours and type | `src/styles/site.css` |
| Photos | `tools/prep_photos.py`, which crops and strips metadata |
| Dashboard and Wi-Fi screenshots | `tools/capture_gui.py`, which fills the real pages with made-up data |
| CAD pictures, 3D model, video | `tools/render_mini.py`, `tools/make_video.py` |

Photos are tight crops on purpose: the originals show work screens. Check the
background before adding one.

`python tools/check_site.py` looks for broken links and pages too wide for a phone.
Start `npm run preview -- --port 4399` first.

## Hosting

Amplify app `hal9000` builds this folder on every push to `main`, using the
`amplify.yml` in the repository root. Two app settings go with it: the variable
`AMPLIFY_MONOREPO_APP_ROOT` = `site`, and a rewrite of `/<*>` to `/404.html` (404).
