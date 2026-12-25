# 0006 — One Pixi file, one environment per analysis tool

**Status:** Proposed · **Date:** 2026-12-25

## Context
Installing tools was the slowest part of handing work to labellers (mostly Macs, some Windows PCs): Miniforge,
`conda env create`, kernels, and a separate Fiji install. Many labellers have no AI account to help them through it.

## Decision
The repo root has one `pixi.toml` and one `pixi.lock`. Each analysis tool is a Pixi *feature* with its own
*environment* (`review`, `fiji`, `skel`, ...), solved on its own. Labellers install Pixi once and run
`pixi run <task>`; Pixi installs only the environment that task needs, exactly as locked, on macOS, Windows and Linux.

This keeps the rule from [Working in the monorepo](../contributing/monorepo.md) that there is no shared
environment: environments are separate, so a dependency upgrade in one tool can't change another's packages.
What is shared is the file and the lock.

Fiji is not a conda package. The `fiji` environment holds only Python for `shared/fiji/fiji_app.py`, which
installs the official Fiji, turns on the Neuroanatomy (SNT) update site and copies the lab's Fiji scripts.

## Consequences
- `pixi lock` after any `pixi.toml` edit; commit both files together. CI checks the lock and installs each
  environment on all three platforms.
- Intel Macs are not supported by environments with PyTorch.
- Rig software (cameras, Plexon) stays a native install, and GPU training images stay Docker/Apptainer
  ([decision 0005](0005-containers.md)).
- Subproject conda files and `pyproject.toml`s stay valid for people who prefer them.
