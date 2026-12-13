# moalgebry installer: stage 1, test candidate

This is a packaging baseline, not a new installer flow and not for physical
disks. It is not wired into the default image build. Upstream's launcher,
polkit policy, storage probe, executor, and partition behavior are unchanged.
The renamed package takes over the same paths and cannot be co-installed with
`anduinos-installer-beta`. The only Python change makes Live cleanup purge the
new package name from the installed target. Upstream authorship is retained;
this is not an official AnduinOS package.

## Pinned inputs and source

- [Upstream source commit](https://github.com/AiursoftWeb/AnduinOS-Packages/commit/595f996ac3ab687a7524fd8fac05a6e3c53b5571), installer directory and repository licence fetched at that exact commit by the CI build.
- AnduinOS `anduinos-installer-beta` `2.1.0-25+resolute` for amd64, from the
  [signed repository](https://packages.anduinos.com/artifacts/anduinos/dists/resolute-addon/InRelease).
  Use the `.deb` as a packaging input for the generated assets and original
  metadata; the build verifies its exact SHA-256 and checks the 78 Python source
  files against the pinned source before applying the cleanup change. Run
  `./build.sh /path/to/upstream.deb /path/to/moalgebry-installer.deb`.
- The source of the bundled regional APT config is in
  `anduinos-apt-config-for-china/` at the same upstream source commit.
- Installer code: GPL v3 as declared by the upstream package (see
  the upstream repository LICENSE and the `.aosproj`). AppStream metadata: CC0-1.0.
  Preserve upstream attribution and verify asset permissions before releasing
  an ISO or providing the package for distribution.

## Local cleanup test

For the cleanup unit test, make the matching AnduinOS Secure Boot Toolkit
Python modules importable (installed or on `PYTHONPATH`), then run
the pinned upstream test suite with the new package name in the cleanup expectation.

## Required before image integration

1. Install in a disposable Resolute amd64 environment with real dependencies;
   verify the supplied desktop entry, helper paths and policy files.
2. Build a test-only ISO with the replacement, with the package dependencies
   and package version pinned. Do not rely on `Provides` for checks that query
   the upstream package name directly.
3. Compare upstream and replacement ordinary installs on fresh virtual disks,
   then detach the ISO, boot the installed disk, verify the resulting layout,
   and confirm both installer package names are absent from the target.
4. For broader claims run the relevant boot, encryption and dual-boot regressions.
   Keep this separate from the later mode and advanced partition changes.
