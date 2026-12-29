# Installing the lab's analysis tools (Pixi)

One install for the napari review tool, Fiji with SNT, and the automatic tracing tools. You need no conda,
no Python and no AI account. Each tool gets its own environment, downloaded the first time you use it.

| Tool | Command | Environment |
|---|---|---|
| RBPMS review in napari | `pixi run review <run or review folder> --reviewer <initials>` | `review` (about 3 GB, includes PyTorch) |
| Mark clovers | `pixi run mark-clover <images> --field-um 1000 --who <initials>` | `review` |
| Fiji + SNT, once | `pixi run fiji-setup` | `fiji` (Python only) + Fiji itself (about 1 GB) |
| Open Fiji | `pixi run fiji` | `fiji` |
| Automatic skeletons + Sholl | `pixi run trace <stack.tif> -c <config.yaml> -o <results>` | `skel` |
| Not-dendrite scribbles | `pixi run scribble <box>.tif` | `skel` |

`pixi task list` shows every task. Paths you pass are read from the folder your terminal is in, so you can drag a
folder from Finder or Explorer into the terminal.

## 1. Install Pixi (once)

=== "Mac"

    Open **Terminal** and paste:

    ```bash
    curl -fsSL https://pixi.sh/install.sh | sh
    ```

    Close Terminal and open it again.

=== "Windows"

    Open **PowerShell** and paste:

    ```powershell
    powershell -ExecutionPolicy ByPass -c "irm -useb https://pixi.sh/install.ps1 | iex"
    ```

    Close PowerShell and open it again.

Check: `pixi --version` prints a version.

## 2. Get the repository (once)

With [GitHub Desktop](https://desktop.github.com): **File > Clone repository > URL**, `Gokoffski-Lab/lab`.
Or in the terminal: `git clone https://github.com/Gokoffski-Lab/lab.git`.

Then open a terminal in that folder (GitHub Desktop: **Repository > Open in Terminal** / **Open in Command Prompt**).

## 3. Run a tool

```bash
pixi run review /path/to/review --reviewer AB
```

The first run downloads the tool's environment (a few minutes). Later runs start at once.
To download the micro-SAM model before you go offline (otherwise it downloads at the first Shift-R):

```bash
pixi run fetch-model
```

## Updating

In GitHub Desktop press **Fetch origin**, then **Pull** (or `git pull`). The next `pixi run` installs whatever
changed in `pixi.lock`. For Fiji and SNT, run `pixi run fiji-setup` again.

## Fiji and SNT

`pixi run fiji-setup` looks for a Fiji you already have (`~/Fiji`, `~/Fiji.app`, Documents, Desktop, Applications).
If it finds none, it downloads the official Fiji into your home folder. Either way it turns on the
**Neuroanatomy** update site (SNT), updates Fiji, and copies the lab's Fiji scripts into the menus
(**Plugins > RGC > Review Fields**). To use a particular Fiji: `pixi run fiji-setup --fiji <the Fiji folder>`,
or set the environment variable `FIJI_DIR`.

Fiji isn't a conda package, so `pixi.lock` doesn't pin its version; the Fiji updater does.

## When something goes wrong

| Problem | Fix |
|---|---|
| `pixi: command not found` | close the terminal and open a new one; on Windows, sign out and in |
| napari: "Failed to create context" / "Could not initialize GLX" (some Linux desktops) | see [RBPMS counting](../workflows/rbpms-count.md) for the pip environment that works there |
| `fiji-setup` can't download Fiji | download Fiji from [fiji.sc](https://fiji.sc), unzip it, then `pixi run fiji-setup --fiji <the Fiji folder>` |
| Fiji updater fails | open Fiji, **Help > Update...**, **Manage Update Sites**, tick **Neuroanatomy**, apply, restart, then run `pixi run fiji-setup` again |
| Intel Mac | not supported by the `review` environment (no current PyTorch for Intel Macs); use a lab Apple-chip Mac or Windows PC |

## For maintainers

- `pixi.toml` (repo root) defines one *feature* per tool and one environment per feature
  ([decision 0006](../decisions/0006-pixi-environments.md)). Add a tool: a `[feature.<name>]` block with its
  dependencies and tasks, plus a line under `[environments]`.
- After editing `pixi.toml`, run `pixi lock` and commit `pixi.toml` and `pixi.lock` together. Only the changed
  environments are solved again. CI checks that the lock is current and installs each environment on macOS,
  Windows and Linux.
- Platforms: `osx-arm64`, `win-64`, `linux-64`.
- The conda files (`analysis/rbpms-count/environment-microsam.yml`, rgc-skel's `pyproject.toml`) keep working
  for anyone who prefers them; keep them in step with `pixi.toml`.
