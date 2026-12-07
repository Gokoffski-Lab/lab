# UCI HPC3

Planned uses: 3D merging of optic-nerve and retina flatmounts (`.lif`, large), fine-tuning behavior pose
models (GPU), and batch imaging/ephys analysis. CRSP is storage only, so compute runs here or on the analysis PC.

SLURM job templates go in `analysis/hpc3/`. HPC3 has no Docker; containerized tools run through Apptainer
(see [Docker and Apptainer](docker.md#hpc3-apptainer)).

## Jobs
| Job | What | Setup and run |
|---|---|---|
| `microsam-count/` | micro-SAM RGC counts (rbpms-count) on one GPU, resumable | [README](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/hpc3/microsam-count) |

## Logging in
`ssh <UCInetID>@hpc3.rcic.uci.edu` (password + Duo). Set up a key once with `ssh-keygen -t ed25519` and
`ssh-copy-id`, and a `Host hpc3` entry in `~/.ssh/config`. Keep accounts and usernames out of the repo.

!!! note "TODO"
    Add account/allocation info, how to stage data from CRSP, module loads, and a working example job.
