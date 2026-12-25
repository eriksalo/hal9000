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
| CAD pictures, 3D model, video | `tools/render_mini.py`, `tools/make_video.py` |

Photos are tight crops on purpose: the originals show work screens. Check the
background before adding one.

`python tools/check_site.py` looks for broken links and pages too wide for a phone.
Start `npm run preview -- --port 4399` first.

## Going live on Amplify

The `hal9000` app already serves this domain from the old `frontend/` folder.
Change all three together:

1. Replace the `amplify.yml` in the repository root with `site/amplify.yml`.
2. Add the environment variable `AMPLIFY_MONOREPO_APP_ROOT` = `site`.
3. Under Rewrites and redirects, change the `/<*>` rule from `/index.html` (404-200)
   to `/404.html` (404). Otherwise missing pages show the home page.
