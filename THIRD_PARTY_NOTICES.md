# Third-party notices

Ops is licensed under the GNU Affero General Public License, version 3 or any
later version (see `LICENSE`).
It uses the third-party software and assets listed below, each under its own licence.

## Dependencies

This section is generated in CI from a CycloneDX SBOM (made with syft) by
`scripts/licence_check.py`. To refresh it locally:

```bash
syft dir:. -o cyclonedx-json=sbom.cdx.json
python3 scripts/licence_check.py sbom.cdx.json --write-notices THIRD_PARTY_NOTICES.md
```

<!-- BEGIN GENERATED DEPENDENCIES: do not edit, run scripts/licence_check.py -->
_No third-party dependencies yet._
<!-- END GENERATED DEPENDENCIES -->

## Bundled assets

Fonts, icons and service logos shipped with Ops. Each entry records the
source and licence. Service logos are trademarks of their owners and are used
only to identify the service.

_None yet._

## External programs

Programs Ops runs as separate processes, not linked into Ops. Where a program
downloads data with its own terms of use, those terms are named here.

_None yet._
