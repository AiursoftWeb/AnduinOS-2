# moalgebry changes from AnduinOS 2

## 2026-12-12: system emblem overlay

Adds `moalgebry-branding` 0.1.0. Existing upstream files are unchanged.
The image builder already discovers numbered stages, so no build-script edit is
needed. The package leaves distribution identity, wordmarks, themes, installer,
and update sources alone.

New files:

- `CHANGES.md`: this change record.
- `mods/87-branding-package/install.sh`: builds and installs the local `.deb`
  using temporary storage.
- `mods/87-branding-package/package/DEBIAN/control`: metadata and base-files
  dependency.
- `mods/87-branding-package/package/DEBIAN/postinst`: reserves the existing
  system emblem path with a dpkg diversion and sets up a relative symlink.
- `mods/87-branding-package/package/DEBIAN/prerm`: removes the package's link
  and restores the original emblem when the overlay is removed.
- `mods/87-branding-package/package/usr/share/pixmaps/moalgebry-logo.svg`:
  reflection-free system emblem based on the supplied artwork.
- `mods/87-branding-package/package/usr/share/icons/hicolor/16x16/apps/moalgebry.png`: 16px icon.
- `mods/87-branding-package/package/usr/share/icons/hicolor/32x32/apps/moalgebry.png`: 32px icon.
- `mods/87-branding-package/package/usr/share/icons/hicolor/48x48/apps/moalgebry.png`: 48px icon.
- `mods/87-branding-package/package/usr/share/icons/hicolor/64x64/apps/moalgebry.png`: 64px icon.
- `mods/87-branding-package/package/usr/share/icons/hicolor/128x128/apps/moalgebry.png`: 128px icon.
- `mods/87-branding-package/package/usr/share/icons/hicolor/256x256/apps/moalgebry.png`: 256px icon.

## 2026-12-12: complete icon size set

At 16, 22 and 24 px, a slightly heavier stroke keeps the small icon readable.
All other raster sizes use the approved drawing without any stroke changes.
The system emblem SVG and the package's install/remove behavior are unchanged.

Updated PNGs: 16, 32, 48, 64, 128, 256 px. Added PNGs: 22, 24, 96,
192, 512, 1024 px. Each is at
`mods/87-branding-package/package/usr/share/icons/hicolor/<size>x<size>/apps/moalgebry.png`.
Added `mods/87-branding-package/package/usr/share/icons/hicolor/512x512@2/apps/moalgebry.png`,
a symlink to the 1024 px PNG for the standard hicolor 2x directory.
