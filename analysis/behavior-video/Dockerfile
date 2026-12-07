# syntax=docker/dockerfile:1
#
# Container image for the PDCT analysis pipeline (analysis/behavior-video).
# Build from the REPO ROOT, because the image also needs shared/python (behavior_schema, labnaming):
#
#   docker build -f analysis/behavior-video/Dockerfile --target cpu  -t pdct-analysis:cpu .
#   docker build -f analysis/behavior-video/Dockerfile --target test .              # runs the tests
#   docker build -f analysis/behavior-video/Dockerfile --target gpu  -t pdct-analysis:gpu .
#
# Targets
#   cpu   manifest, qc, kinematics, report: everything except DeepLabCut. Small, runs anywhere.
#   test  cpu + pytest, run at build time. CI uses this.
#   gpu   cpu + PyTorch (CUDA 12.8 wheels, needed for the RTX 5070 Ti / Blackwell sm_120) + DeepLabCut 3.
#         Needs an NVIDIA driver and the NVIDIA Container Toolkit on the host (or `apptainer --nv` on HPC3).
#
# Data is never baked in: mount a working folder at /work (see compose.yaml and docs/setup/docker.md).
# Paths in config.toml are relative to /work. The Dockerfile.dockerignore next to this file only lets
# code into the build context, so recordings sitting in the checkout can't end up in an image.

ARG PYTHON_VERSION=3.11

# ---------------------------------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS cpu

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/opt/lab/analysis/behavior-video

WORKDIR /opt/lab

# Dependencies first so code edits don't reinstall them.
# labnaming reads ../vocab.json relative to itself, so shared/python is installed editable.
COPY shared/vocab.json shared/vocab.json
COPY shared/python shared/python
COPY analysis/behavior-video/requirements.txt analysis/behavior-video/requirements.txt
RUN pip install -e shared/python -r analysis/behavior-video/requirements.txt

COPY analysis/behavior-video analysis/behavior-video

# Run as an ordinary user. compose.yaml maps it to your own UID so files written to /work are yours.
RUN useradd --create-home --uid 1000 lab && mkdir /work && chown lab:lab /work
USER lab
WORKDIR /work

LABEL org.opencontainers.image.source="https://github.com/Gokoffski-Lab/lab" \
      org.opencontainers.image.description="PDCT behavior-video analysis pipeline (analysis/behavior-video)"

ENTRYPOINT ["python", "-m", "pipeline"]
CMD ["status"]

# ---------------------------------------------------------------------------------------------------
FROM cpu AS test
WORKDIR /opt/lab/analysis/behavior-video
RUN python -m pytest -q -p no:cacheprovider

# ---------------------------------------------------------------------------------------------------
FROM cpu AS gpu

# PyTorch bundles its own CUDA runtime, so no CUDA base image is needed: the host only needs a driver
# new enough for CUDA 12.8. Plain `pip install torch` is not enough for Blackwell (see CLAUDE.md).
ARG TORCH_VERSION=2.8.0
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cu128
ARG DLC_VERSION=3.0.3

USER root
# libgl/libglib: OpenCV and DeepLabCut's video readers; ffmpeg: video decoding for inference.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*
RUN pip install "torch==${TORCH_VERSION}" torchvision --index-url "${TORCH_INDEX_URL}" \
 && pip install "deeplabcut==${DLC_VERSION}"
USER lab

# Model weights (SuperAnimal, torch hub) download on first use; point the cache at the mounted
# working folder so they persist between runs instead of vanishing with the container.
ENV HF_HOME=/work/.cache/huggingface \
    TORCH_HOME=/work/.cache/torch \
    MPLCONFIGDIR=/tmp/matplotlib
