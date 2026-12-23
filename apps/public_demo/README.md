# Public hazard map (demonstration)

A static website that shows what a public hazard service could look like. Every hazard, car and report
is invented and marked `mock`. It has no server, database, token or link to a real vehicle.

- `site/` is what gets published. `site/api/v1/` holds the data files, in the format of `contracts/`.
- `generate.py` builds the data files, using the severity rules and ranking in `packages/hazard_geo`.
- `roads.json` holds road shapes from OpenStreetMap (ODbL 1.0).

```bash
python apps/public_demo/generate.py                              # after changing the hazards
python -m http.server 8765 --directory apps/public_demo/site     # view at http://localhost:8765
```

To publish, push `site/` to the `gh-pages` branch, which GitHub Pages serves:

```bash
git push origin "$(git subtree split --prefix=apps/public_demo/site)":refs/heads/gh-pages
```

The ranking is a starting order and has not been calibrated on real drives.
