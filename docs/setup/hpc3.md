# UCI HPC3

Planned uses: 3D merging of optic-nerve and retina flatmounts (`.lif`, large), fine-tuning behavior pose
models (GPU), and batch imaging/ephys analysis. CRSP is storage only, so compute runs here or on the analysis PC.

SLURM job templates go in `analysis/hpc3/`. HPC3 has no Docker; containerized tools run through Apptainer
(see [Docker and Apptainer](docker.md#hpc3-apptainer)).

!!! note "TODO"
    Add account/allocation info, how to stage data from CRSP, module loads, and a working example job.
