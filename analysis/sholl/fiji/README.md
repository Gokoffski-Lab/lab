# Fiji / SNT scripts for Sholl

Fiji scripts (`.groovy`, `.ijm`) in this folder are copied into Fiji's **Plugins > Sholl** menu by
`pixi run fiji-setup` (see [Installing the analysis tools](https://gokoffski-lab.github.io/lab/setup/pixi/)).

`pixi run preprocess <params>` runs `preprocess.groovy` from here headless. That script isn't committed yet:
the preprocessing chain from the October sweep (rolling ball 15 µm → CLAHE ~30 µm blocks, clip 2 →
Tubeness σ 0.75 µm → hysteresis, high p99.8 / low 20 %, soma-connected) goes here as `preprocess.groovy`,
then SNT auto-trace and 3D Sholl as their own scripts.
