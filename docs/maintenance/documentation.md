# Maintaining the documentation

The repository and the MkDocs wiki use the same Markdown sources. Reader guides live once under `docs/`; `docs/index.md` is the Home page. Each other Markdown file appears exactly once in `mkdocs.yml`, under the category whose name matches its folder:

| Navigation category | Source folder |
| --- | --- |
| Getting started | `docs/getting-started/` |
| Model context | `docs/model-context/` |
| Providers and caching | `docs/providers-and-caching/` |
| Runs and analysis | `docs/runs-and-analysis/` |
| Maintenance | `docs/maintenance/` |

To add a guide, create one Markdown file in its category and add its path to `nav` in `mkdocs.yml`. Link to the `.md` source from other guides using relative paths. Keep assets in the existing asset directories, and check iframe URLs against the rendered page directory. MkDocs turns source links into site URLs. Do not copy a guide into a separate wiki tree.

## Public Markdown outside docs

`scripts/documentation-sources.json` lists exact exceptions, each with a reason. It preserves brief conventional entries such as the root README, contribution/security entry points and directory pointers; each links to a canonical guide and has a line limit. Runtime instructions stay at the paths read by the application, and the bundled vendor license stays beside its asset. Runtime and legal exceptions name the public loader, manifest or asset that justifies them. The [Researcher context guide](../model-context/researcher-context.md) explains the distinction between a reader guide and loaded instructions. [Vendor maintenance](frontend-vendor.md) holds the update procedure; its old location retains attribution and a link.

Add reader documentation under `docs/`, rather than adding an exception for a new guide. An intentional new runtime file or legal notice needs an exact, justified registry entry. There are no directory-wide exceptions for code, context or vendor folders.

## Validate a change

Install `requirements-docs.txt` in the documentation environment described in the [README](https://github.com/franxi2953/droplogic-harness/blob/main/README.md), then run from the repository root:

```sh
python -m unittest discover -s tests -p test_documentation.py -v
python scripts/check_documentation.py --build --site-dir /tmp/harness-docs-preview
```

On Windows, choose a temporary output path such as `--site-dir "$env:TEMP/harness-docs-preview"`. Without `--build`, the checker validates the source inventory; with `--site-dir` alone it also audits an existing build. The build command invokes `mkdocs build --strict` and then checks rendered HTML links, anchors, images, scripts, stylesheets, CSS URLs and iframes, including the `/droplogic-harness/` Pages prefix.

The source inventory uses Git's tracked files plus new nonignored files, so a new public guide fails before it is committed. Ignored private run data, local environments and generated output are not read. Deleted tracked sources, orphan pages, duplicate navigation entries, missing files, wrong category folders, stale exceptions and unclassified public Markdown fail validation. The negative tests create temporary repositories and sites, leaving product sources untouched.

External websites are not contacted, and static checks do not execute JavaScript. After changing navigation or assets, serve the generated site locally under its Pages prefix, open both visual guides, exercise their embedded demos, and check search and the narrow-screen menu. Record browser and viewport coverage separately from the link audit. The automated workflow runs the checker and its tests; browser smoke remains a local review step.

The **Documentation** workflow runs only through `workflow_dispatch`. Its `publish` input defaults to `false`: ordinary manual validation uploads a preview artifact. Deployment requires explicitly selecting that input and the configured GitHub Pages environment. Building or checking locally never publishes anything.
