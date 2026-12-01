# 0005 — Containers for analysis, native installs at the rig

**Status:** Proposed · **Date:** 2026-12-01

## Decision
Analysis tools that need a heavy or fragile environment (GPU PyTorch, DeepLabCut, later spike sorting)
ship a Docker image built from their own `Dockerfile`. Acquisition software that talks to hardware at the
rig stays a native install. On HPC3 the same images run through Apptainer, because HPC3 has no Docker.

| Tool | Container? | Why |
|---|---|---|
| `analysis/behavior-video/` (DeepLabCut) | **Yes**: `cpu` and `gpu` images | CUDA 12.8 PyTorch for the RTX 5070 Ti + DLC 3 is the hardest environment in the lab to reproduce. One image runs on the analysis PC, a laptop and HPC3. |
| `acquisition/behavior-video/` (PySide6 + Spinnaker) | **No** | GigE Vision cameras need camera discovery broadcasts, jumbo frames and the Spinnaker driver on the host NIC. Docker Desktop on Windows runs containers inside a VM behind NAT, so the cameras can't be reached reliably, and a Qt GUI has no display there. Timing jitter would also threaten frame timestamps. Use the pinned `requirements.txt` + the Spinnaker installer. |
| `acquisition/ephys/` (`pl2_to_mat.m`) | **No, for now** | MATLAB needs a licence inside the container, and Plexon's `.pl2` reader is a Windows DLL. Conversion stays on the Windows analysis PC. |
| Future ephys analysis (Python: SpikeInterface, Kilosort 4) | **Yes, when it exists** | Same reason as DeepLabCut: GPU sorters with pinned CUDA. Planned as `analysis/ephys-sorting/` with its own `Dockerfile`, reading the `.mat`/`.bin` files that conversion produces. |

## Rules
- Each image is built from its subproject's own `Dockerfile` with the **repo root** as build context
  (so it can install `shared/python`), and a `Dockerfile.dockerignore` allowlist so only code enters the
  build. No data, credentials, hostnames or CRSP paths go into an image; data is mounted at run time.
- Images are published to `ghcr.io/gokoffski-lab/<image>` by CI. Tags: `cpu`/`gpu` follow `main`;
  `cpu-<version>`/`gpu-<version>` come from a release tag (`behavior-video-v1.0`) and are what papers cite.
- A native install keeps working: the image is a convenience, not the only way to run a tool.

## Consequences
- Lab members on the analysis PC need Docker Desktop (WSL 2 backend) and a current NVIDIA driver. Linux
  machines need Docker Engine + the NVIDIA Container Toolkit.
- GPU images are large (about 13 GB unpacked, mostly PyTorch's CUDA libraries; the cpu image is about 1 GB). Pull once; updates reuse layers.
- The `ghcr.io` package has to be made public once by an org owner so it can be pulled without logging in.
