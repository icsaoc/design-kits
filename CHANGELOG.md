# Changelog

All notable changes to this repository are recorded here. Versions follow
[Semantic Versioning](https://semver.org/): file paths and the JSON contracts that agents and tools
read are the public interface.

## 2.0.0 — 2026-12-09

### Breaking

- Component contracts (`components/<slug>.json`) move to `schemaVersion: 2`. Values are now extracted
  from what each preview renders. Every v1.0.0 value survives verbatim, either under its old key, in
  `legacy`, or in `provenance.replaced` when the preview does not render it.
- TikTok: the duplicate previews `preview/bottom-info.html`, `bottom-nav.html`, `editorial-cover.html`,
  `right-rail.html`, `top-tab.html` and `video-card.html` are removed. Use the matching
  `preview/component-*.html` files.
- TikTok: the `linshi/` token-editor prototype is removed.
- UI kit quality reports move from `<Kit>/ui_kits/*/quality-report.json` to `.github/quality/<Kit>/`.
  `library-consumption.json` no longer lists them as UI kit files.

### Added

- `library-consumption.json` for 21th, Barbie, Google, MotionFit and Nerv. Every
  `library-consumption.json` now states `componentContractKind`, so consumers know how far to trust
  each spec.
- `tools/validate-kits.py`, `tools/audit-contracts.py` and `tools/extract-contract.py`, with
  `tools/contract-kinds.json` and `tools/contract-scaffold.json`.
- A CI workflow that runs the validator and the contract audit on every push.
- `CHANGELOG.md`.

### Changed

- README rebuilt on the XAOC README Kit v1.2.1: local SVG badges instead of shields.io, collection
  totals in the Overview text, and the same brand disclaimer and trademark terms.
- GoldenTime: the last three specs (`button`, `card`, `chart-panel`) are migrated, so every
  GoldenTime spec now follows the same contract.

### Fixed

- TikTok `README.md` and `SKILL.md`, and the Claude token sheet, no longer point to the removed
  `linshi/` editor. The TikTok `SKILL.md` stylesheet example uses a real relative path.
- Volcengine `README.md` no longer tells agents to read `snippets/sidenav-icons.json`, which never
  shipped. The icons are inline in the sidenav preview, as `library-consumption.json` already said.
  The file tree lists all eight UI kit pages.

## 1.0.0

- First public release: sixteen reconstructed design systems.
