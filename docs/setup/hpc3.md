# UCI HPC3

Planned uses: 3D merging of optic-nerve and retina flatmounts (`.lif`, large), fine-tuning behavior pose
models (GPU), and batch imaging/ephys analysis. CRSP is storage only, so compute runs here or on the analysis PC.

SLURM job templates go in `analysis/hpc3/`. HPC3 has no Docker; containerized tools run through Apptainer
(see [Docker and Apptainer](docker.md#hpc3-apptainer)).

## Jobs
| Job | What | Setup and run |
|---|---|---|
| `microsam-count/` | micro-SAM RGC counts (rbpms-count) on one GPU, resumable; `rbpms` submits and watches | [README](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/hpc3/microsam-count) |

## Logging in
`ssh <UCInetID>@hpc3.rcic.uci.edu` (password + Duo). Set up a key once with `ssh-keygen -t ed25519` and
`ssh-copy-id`, and a `Host hpc3` entry in `~/.ssh/config`. Keep accounts and usernames out of the repo.

## Slurm in five commands
Login nodes are for editing, `git` and submitting; anything heavy (Python, VSCode, notebooks) runs in a job.

| Command | What it does |
|---|---|
| `sbatch -A <account> job.sbatch args…` | queue a batch script; prints the job id. `#SBATCH` lines at the top set partition, GPUs, memory, time |
| `squeue -u $USER` | your queued (`PD`) and running (`R`) jobs; the last column says why a job waits |
| `sacct -j <id>` / `seff <id>` | state, run time and exit code of a job; `seff` shows memory and CPU use after it ends |
| `scancel <id>` | stop a job |
| `srun -A <account> -p free --pty bash -i` | an interactive shell on a compute node (add `-p gpu --gres=gpu:1` for a GPU) |

`sbank balance statement -u $USER` lists the accounts you can charge. Partitions: `standard` and `gpu` charge the
lab account; `free` and `free-gpu` cost nothing but can be pre-empted. Keep account names out of the repo:
put them in `~/.config/lab-hpc3.env` on HPC3 (see `rbpms setup`).

For micro-SAM counting use [`rbpms`](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/hpc3/microsam-count),
which wraps these commands, and also starts VSCode on a compute node the way RCIC requires
([RCIC: using VSCode](https://rcic.uci.edu/account/login.html#using-vscode)): never connect VSCode to a login node.

!!! note "TODO"
    Add account/allocation info, how to stage data from CRSP, module loads, and a working example job.
