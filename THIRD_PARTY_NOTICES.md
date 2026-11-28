# Third-party notices

Watt Code is released under the MIT license (see `LICENSE`). This file lists the
third-party work it contains or depends on.

## Code adapted from DeepSeek Harness

`packages/runtime/watt_code_runtime/files.py` (`read_file`, `write_file`,
`edit_file`) is a Python rewrite of the read, write and edit tools of
[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)
(`packages/fs/tool-fs` and `packages/fs/fs-local`), which is distributed under
this license:

```
MIT License

Copyright (c) 2026 DeepSeek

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
```

## DeepSeek Harness itself

The plugins run inside DeepSeek Harness and import its packages
(`@deepseek-ai/*`) and the `react` and `react-dom` it ships. None of these is
included in this repository: `scripts/setup.sh` clones DeepSeek Harness, and the
plugin build resolves them from that checkout.

## Python packages

No Python package is included in this repository. `scripts/deploy.sh` and the
tests install them with uv from the lock files, with hashes required. The
packages named directly:

| Package | Used by | License |
|---|---|---|
| [pydantic](https://github.com/pydantic/pydantic) | runtime, semantic service | MIT |
| [httpx2](https://github.com/pydantic/httpx2) | runtime | BSD-3-Clause |
| [datamodel-code-generator](https://github.com/datamodel-code-generator/datamodel-code-generator) | runtime | MIT |
| [openai](https://github.com/openai/openai-python) | semantic service | Apache-2.0 |
| [mcp](https://modelcontextprotocol.io) | semantic service, test support | MIT |
| [uvicorn](https://uvicorn.dev/) | semantic service, test support | BSD-3-Clause |

The lock files (`packages/runtime/requirements.lock`,
`packages/semantic-service/requirements.lock`, `tests/support/requirements.lock`)
also pin what those packages depend on. Licenses as each package's metadata
states them:

- MIT: annotated-types, anyio, attrs, black, genson, h11, inflect, isort,
  jaraco-functools, jiter, jsonschema, jsonschema-specifications, mcp-types,
  more-itertools, mypy-extensions, platformdirs, pydantic-core, pyjwt, pytokens,
  pyyaml, referencing, rpds-py, truststore, typeguard, typing-inspection
- MIT-0: cffi
- MIT or Apache-2.0: sniffio
- BSD-3-Clause: click, httpcore2, idna, jinja2, markupsafe, pycparser,
  sse-starlette, starlette
- Apache-2.0: argcomplete, opentelemetry-api, python-multipart
- Apache-2.0 or BSD-3-Clause: cryptography
- Apache-2.0 or BSD-2-Clause: packaging
- MPL-2.0: pathspec
- PSF-2.0: typing-extensions
- Pinned for other platforms and not installed on macOS, so not read here:
  httpx2-jsfetch, pywin32

## Tools and data used but not included

- [uv](https://github.com/astral-sh/uv) installs the runtime's Python and the
  packages above; [ruff](https://github.com/astral-sh/ruff) lints and formats.
- The runtime's `rg` is the ripgrep that DeepSeek Harness ships.
- The bench (`bench/`) judges with [SWE-bench](https://github.com/SWE-bench/SWE-bench)
  and takes library tasks from Commit0 (the `wentingzhao/commit0_combined` dataset).
  Their code is fetched on the judging machine and is not in this repository.

## Benchmark data included

- Four problem sets under `bench/problem-sets/` (`1391f0d3-15`, `68dac692-1`,
  `784fb5b3-2`, `9fa2c253-2`) contain rows of the SWE-bench dataset as it
  publishes them, including each problem statement, which is the text of an issue
  filed by its author in the upstream project.
- The other problem sets hold Commit0 identifiers, commits and setup recipes.
- `BASE_DOCKERFILE` in `bench/watt_bench/panda/library_judge.py` follows the base
  image of Commit0's harness.
- `bench/contestants/dsh-*.patch.yml` and `.oxlintrc.json` follow DeepSeek
  Harness's default profile and lint rules (MIT, above).
