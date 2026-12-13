# Third-party notices

The local UI includes the official [Beer CSS 5.0.3 distribution](https://registry.npmjs.org/beercss/-/beercss-5.0.3.tgz).
Its MIT license is in [LICENSE.beercss](material_ui/LICENSE.beercss).
The same distribution includes [Google Material Symbols](https://developers.google.com/fonts/docs/material_symbols) font files.
Copyright 2026 Google LLC. See the [Apache License 2.0](material_ui/LICENSE.material-symbols-apache).

## Optional frame collector for wheel navigation

Wheel navigation and the optional trial can run a separately installed [PresentMon 2.6.1](https://github.com/GameTechDev/PresentMon/tree/v2.6.1)
console. The optional [local build script](scripts/build_trial_presentmon.py) uses
[PresentMon under the MIT license](https://github.com/GameTechDev/PresentMon/blob/v2.6.1/LICENSE.txt)
and [cereal 1.3.2 under the BSD 3-Clause license](https://github.com/USCiLab/cereal/blob/v1.3.2/LICENSE).
The local build changes console wakeups and ETW buffering for the importer's capture sessions.
The importer does not bundle either collector executable.

## FH6 car names

The default car-name lookup reads the FH6 section of the [FH6 Livery Viewer car table](https://fastly.jsdelivr.net/gh/hx-zh/fh6-livery-viewer@main/cars.json).

The upstream FH6 Livery Viewer project is licensed under
[AGPL-3.0](https://github.com/Hx-zh/fh6-livery-viewer/blob/main/LICENSE).
The car-name table is retrieved at runtime and is not bundled
with this repository.

## FH6 surface and decal reader

The FH6 surface and decal reader in `livery_vinyls.py` adapts the
[Forza Horizon Livery Inspector format reader](https://github.com/Dr-hydra/forza-horizon-livery-inspector/blob/d13720385d9551390dac4cf13ebfd157c1c59d88/fh_livery_inspector/gyvl.py).

MIT License

Copyright (c) 2026 Dr.Hydra

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
