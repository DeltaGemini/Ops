# Third-party notices

Ops is licensed under the GNU Affero General Public License, version 3 or any
later version (see `LICENSE`).
It uses the third-party software and assets listed below, each under its own licence.

## Dependencies

This section is generated in CI from a CycloneDX SBOM (made with syft) by
`scripts/licence_check.py`. To refresh it locally:

```bash
scripts/sbom.sh sbom.cdx.json
python3 scripts/licence_check.py sbom.cdx.json --write-notices THIRD_PARTY_NOTICES.md
```

It lists the dependencies shipped in Ops itself (hub, agent and web UI).
Build and test tools are not shipped and are not listed.

<!-- BEGIN GENERATED DEPENDENCIES: do not edit, run scripts/licence_check.py -->
| Package | Version | Licence | Package URL |
|---|---|---|---|
| @dnd-kit/accessibility | 3.1.1 | MIT | pkg:npm/%40dnd-kit/accessibility@3.1.1 |
| @dnd-kit/core | 6.3.1 | MIT | pkg:npm/%40dnd-kit/core@6.3.1 |
| @dnd-kit/sortable | 10.0.0 | MIT | pkg:npm/%40dnd-kit/sortable@10.0.0 |
| @dnd-kit/utilities | 3.2.2 | MIT | pkg:npm/%40dnd-kit/utilities@3.2.2 |
| annotated-doc | 0.0.7 | MIT | pkg:pypi/annotated-doc@0.0.7 |
| annotated-types | 0.8.0 | MIT | pkg:pypi/annotated-types@0.8.0 |
| anyio | 4.16.0 | MIT | pkg:pypi/anyio@4.16.0 |
| cffi | 2.1.1 | MIT-0 | pkg:pypi/cffi@2.1.1 |
| click | 8.5.1 | BSD-3-Clause | pkg:pypi/click@8.5.1 |
| cryptography | 51.0.0 | Apache-2.0 OR BSD-3-Clause | pkg:pypi/cryptography@51.0.0 |
| fastapi | 0.165.0 | MIT | pkg:pypi/fastapi@0.165.0 |
| github.com/coder/websocket | v1.8.14 | ISC | pkg:golang/github.com/coder/websocket@v1.8.14 |
| h11 | 0.16.0 | MIT | pkg:pypi/h11@0.16.0 |
| idna | 3.20 | BSD-3-Clause | pkg:pypi/idna@3.20 |
| opentelemetry-api | 1.45.3 | Apache-2.0 | pkg:pypi/opentelemetry-api@1.45.3 |
| pycparser | 3.12 | BSD-3-Clause | pkg:pypi/pycparser@3.12 |
| pydantic | 2.14.4 | MIT | pkg:pypi/pydantic@2.14.4 |
| pydantic-core | 2.50.5 | MIT | pkg:pypi/pydantic-core@2.50.5 |
| react | 19.3.1 | MIT | pkg:npm/react@19.3.1 |
| react-dom | 19.3.1 | MIT | pkg:npm/react-dom@19.3.1 |
| scheduler | 0.28.0 | MIT | pkg:npm/scheduler@0.28.0 |
| starlette | 1.10.0 | BSD-3-Clause | pkg:pypi/starlette@1.10.0 |
| tslib | 2.9.1 | 0BSD | pkg:npm/tslib@2.9.1 |
| typing-extensions | 4.16.0 | PSF-2.0 | pkg:pypi/typing-extensions@4.16.0 |
| typing-inspection | 0.4.5 | MIT | pkg:pypi/typing-inspection@0.4.5 |
| uvicorn | 0.55.0 | BSD-3-Clause | pkg:pypi/uvicorn@0.55.0 |
| websockets | 17.4 | BSD-3-Clause | pkg:pypi/websockets@17.4 |
<!-- END GENERATED DEPENDENCIES -->

## Bundled assets

Fonts, icons and service logos shipped with Ops. Each entry records the
source and licence. Service logos are trademarks of their owners and are used
only to identify the service.

_None yet._

## Icons loaded from a CDN (not bundled)

Ops ships no icon files. Browsers showing the dashboard load tile icons from
a public CDN (jsDelivr by default, see `OPS_ICON_CDN`) from these sets. Logos
are trademarks of their owners and identify their service only.

| Set | Licence | Source |
|---|---|---|
| Dashboard Icons | Apache-2.0 | https://github.com/homarr-labs/dashboard-icons |
| selfh.st icons | CC-BY-4.0 | https://github.com/selfhst/icons |
| Material Design Icons | Pictogrammers Free License (icons Apache-2.0) | https://github.com/Templarian/MaterialDesign-SVG |
| Simple Icons | CC0-1.0 collection; some icons carry their own licence, and brand guidelines apply | https://github.com/simple-icons/simple-icons |

## Bundled fonts

| Font | Used for | Licence | Source |
|---|---|---|---|
| Antonio (variable, Latin subset), © 2013 The Antonio Project Authors | the built-in Jefferies and Occupation themes | SIL Open Font License 1.1 (`web/public/fonts/Antonio-OFL.txt`) | https://github.com/googlefonts/antonioFont, packaged as `@fontsource-variable/antonio` 5.3.0 |
| Barlow Condensed (weights 500 and 700, Latin subset), © 2017 The Barlow Project Authors | the built-in Sortie theme | SIL Open Font License 1.1 (`web/public/fonts/BarlowCondensed-OFL.txt`) | https://github.com/jpt/barlow, packaged as `@fontsource/barlow-condensed` 6.0.2 |

## Container base images

The published container images are built on these base images. The
operating-system packages inside them, and their licences, are recorded in
the SBOM attestation attached to each image.

| Image | Used for | Source |
|---|---|---|
| `python:3.13-slim` (Debian) | hub image | https://hub.docker.com/_/python |
| `gcr.io/distroless/static-debian13` | agent and scanner worker images | https://github.com/GoogleContainerTools/distroless |

## External programs

Programs Ops runs as separate processes, not linked into Ops. Where a program
downloads data with its own terms of use, those terms are named here.

| Program | Used for | Licence | Source |
|---|---|---|---|
| Trivy, © Aqua Security | image vulnerability scans by the scanner worker. Not shipped with Ops: you run the official image (`ghcr.io/aquasecurity/trivy`) as a helper container, at the version you pin, and the worker runs that program | Apache-2.0 | https://github.com/aquasecurity/trivy |

**Trivy's vulnerability database.** Trivy downloads its database (`trivy-db`,
published by Aqua Security) when it scans. The database is compiled from
public advisories: Linux distributions' security trackers, the National
Vulnerability Database, and language ecosystems' advisory databases such as
the GitHub Advisory Database. Some of these sources set their own terms of
use; trivy-db's documentation lists its sources
(https://github.com/aquasecurity/trivy-db). Ops stores only the vulnerability
IDs, package versions, titles and links its findings show.
