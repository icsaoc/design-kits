# Changelog

All notable changes to this repository are recorded here. Versions follow
[Semantic Versioning](https://semver.org/): file paths and the JSON contracts that agents and tools
read are the public interface.

## 2.0.0 — 2026-12-09

### Breaking

- Eleven kits move their component contracts (`components/<slug>.json`) from the unversioned v1.0.0
  format to `schemaVersion: 2` with `sourceKind: "preview-contract"`, extracted from what each preview
  renders: 21th, Apple, Barbie, Doubao, GoldenTime, Google, Minimalist, MotionFit, Nerv, Vercel and
  VibeCamp.
- Claude and TikTok were already on `schemaVersion: 2`. Their specs are re-extracted the same way and
  change `sourceKind` from `preview-derived` to `preview-contract`.
- In those thirteen kits, `semanticTypeCandidates` changes from a list of strings to a list of
  `{type, evidence}` objects. Every other v1.0.0 key survives with its exact value: under the same
  key, in `legacy`, or in `provenance.replaced` when the preview does not render it.
  `tools/audit-contracts.py --baseline` checks this.
- TRAE, TRAEWork and Volcengine contracts keep their v1.0.0 kinds (`structured-spec`,
  `utility-aggregation`, `preview-contract`). One TRAE description drops the name of an internal
  build script.
- TikTok: the duplicate previews `preview/bottom-info.html`, `bottom-nav.html`, `editorial-cover.html`,
  `right-rail.html`, `top-tab.html` and `video-card.html` are removed. Use the matching
  `preview/component-*.html` files.
- TikTok: the `linshi/` token-editor prototype is removed.
- UI kit quality reports move from `<Kit>/ui_kits/*/quality-report.json` to `.github/quality/<Kit>/`.
  `library-consumption.json` no longer lists them as UI kit files.

### Added

- `library-consumption.json` for 21th, Barbie, GoldenTime, Google, MotionFit and Nerv, so all sixteen
  kits now have one. Each states `componentContractKind`, so consumers know how far to trust each spec.
- `tools/validate-kits.py`, `tools/audit-contracts.py` and `tools/extract-contract.py`, with
  `tools/contract-kinds.json` and `tools/contract-scaffold.json`.
- A CI workflow that runs the validator and the contract audit on every push.
- `CHANGELOG.md`.

### Changed

- README rebuilt on the XAOC README Kit v1.2.1: local SVG badges instead of shields.io, collection
  totals in the Overview text, and the same brand disclaimer and trademark terms.
- `extract-contract.py` no longer points to `components.css` in kits that do not ship one
  (21th, Barbie, GoldenTime, Google, MotionFit, Nerv). There, the contract names the preview's
  `<style>` block as the component CSS.

### Fixed

- TikTok `README.md` and `SKILL.md` describe the icons that actually ship: 12 Phosphor fill glyphs in
  `assets/icons/`, loaded by the previews as `ph:<name>-fill`. The docs previously listed 40 line icons
  in a `/icons` folder that does not exist, and named icons the previews never use.
- TikTok `README.md` and `SKILL.md`, and the Claude token sheet, no longer point to the removed
  `linshi/` editor. The TikTok `SKILL.md` stylesheet example uses a real relative path.
- Volcengine `README.md` no longer tells agents to read `snippets/sidenav-icons.json`, which never
  shipped. The icons are inline in the sidenav preview, as `library-consumption.json` already said.
  The file tree lists all eight UI kit pages.

### Known issues

- Contracts in 21th, Barbie, GoldenTime, Google, MotionFit and Nerv still name `components.css`, which
  those kits do not ship. The extractor fix above applies when the contracts are next regenerated.

## 1.0.0

- First public release: sixteen reconstructed design systems.
