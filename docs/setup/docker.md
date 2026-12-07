# Docker and Apptainer

Some analysis tools ship as container images so everyone gets the same environment
([decision 0005](../decisions/0005-containers.md)). Today that's the
[behavior video pipeline](../workflows/behavior-video-pdct.md). Acquisition software at the rig
(cameras, Plexon) is installed natively instead.

| Image | What's inside | Use it for |
|---|---|---|
| `ghcr.io/gokoffski-lab/pdct-analysis:cpu` | pipeline + `shared/python`, no PyTorch | manifest, QC, kinematics, reports, tests. Any machine. |
| `ghcr.io/gokoffski-lab/pdct-analysis:gpu` | the above + PyTorch (CUDA 12.8) + DeepLabCut 3 | training and inference on an NVIDIA GPU |

## Install Docker

=== "Windows (analysis PC)"
    1. Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the **WSL 2** backend.
    2. Update the NVIDIA driver. GPU support in WSL 2 comes from the Windows driver; don't install a driver inside WSL.
    3. Check the GPU is visible: `docker run --rm --gpus all ghcr.io/gokoffski-lab/pdct-analysis:gpu python -c "import torch; print(torch.cuda.get_device_capability(0))"` should print `(12, 0)` on the RTX 5070 Ti.

=== "Linux"
    1. Install [Docker Engine](https://docs.docker.com/engine/install/) and add yourself to the `docker` group.
    2. For a GPU: install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).

=== "macOS"
    Install Docker Desktop. Only the `cpu` image is useful (no CUDA on Macs).

## Run the behavior video pipeline

Everything runs from `analysis/behavior-video/` with `docker compose`. The pipeline reads and writes a
**working folder** mounted at `/work`; the paths in `config.toml` (`./archive`, `./cache`, `./derived`)
are relative to it. Raw video is mounted read-only.

```bash
cd analysis/behavior-video
cp config.toml /path/to/work/config.toml       # optional: your own config
export PDCT_WORK=/path/to/work                  # working folder (default ./work)
export PDCT_ARCHIVE=/path/to/raw/video          # optional; default $PDCT_WORK/archive
export PDCT_UID=$(id -u) PDCT_GID=$(id -g)      # so output files belong to you (Linux/macOS)

docker compose run --rm pipeline status
docker compose run --rm pipeline --config /work/config.toml run --from manifest --to qc
docker compose --profile gpu run --rm pipeline-gpu --config /work/config.toml infer
```
You can put these variables in a `.env` file next to `compose.yaml` instead (it's gitignored).
`compose.yaml` builds the image locally the first time. To use the published image instead, set
`PDCT_IMAGE=ghcr.io/gokoffski-lab/pdct-analysis` and run `docker compose pull`.

On Windows, copy the batch you're processing from CRSP to a local disk first and point `PDCT_ARCHIVE`
there. Reading video over a network share from inside Docker Desktop is slow.

Model weights (SuperAnimal) download on first use into `<work>/.cache/`, so they're reused next time.

## Build an image yourself
From the repo root:
```bash
docker build -f analysis/behavior-video/Dockerfile --target cpu  -t pdct-analysis:cpu .
docker build -f analysis/behavior-video/Dockerfile --target test .    # runs the tests
docker build -f analysis/behavior-video/Dockerfile --target gpu  -t pdct-analysis:gpu .
```
Build arguments `TORCH_VERSION` and `DLC_VERSION` change the pinned PyTorch and DeepLabCut versions.

## HPC3 (Apptainer)
HPC3 doesn't run Docker, but Apptainer runs the same images:
```bash
apptainer pull pdct-gpu.sif docker://ghcr.io/gokoffski-lab/pdct-analysis:gpu    # once, on a login node
apptainer run --nv --bind "$PWD/work:/work" --pwd /work pdct-gpu.sif --config /work/config.toml infer
```
`--nv` passes the GPU through. Put `apptainer run` inside the SLURM job script (templates go in
`analysis/hpc3/`). Keep the `.sif` in your HPC3 home or scratch, never in the repo.

## For maintainers
- CI (`.github/workflows/behavior-video-image.yml`) builds the `test` target on every pull request that
  touches the pipeline, publishes `cpu` from `main`, and publishes `gpu` from release tags
  (`behavior-video-v*`) or a manual run.
- After the first publish, an org owner sets the `pdct-analysis` package to **public** in the
  organisation's GitHub *Packages* settings, so nobody needs to log in to pull it.
- Never `COPY` data, credentials or machine-specific paths into an image. `Dockerfile.dockerignore`
  keeps everything but code out of the build.
