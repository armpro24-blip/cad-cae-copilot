## Edit a STEP part in the browser workbench

Open a part without its modeling history, point to a hole and ask your agent to change its diameter. Inspect the change, undo it or save the edited STEP and project for review.

In a [ten-part trial](https://github.com/armpro24-blip/cad-cae-copilot/issues/960#issuecomment-8134444076), the agent enlarged one bore on a four-hole part from 4.0 to 4.4 mm. The exported diameter checked out. The original mesh failed inspection, so the trial could not establish whether the part still carried the load.

## Install this alpha

Send your agent this request:

```text
Follow https://github.com/armpro24-blip/cad-cae-copilot/blob/v0.1.0-alpha.7/INSTALL.md
Pin both Git dependencies to v0.1.0-alpha.7. Use uvx --python 3.12 for both the doctor and registration. Open the browser workbench.
```

On Ubuntu, if gmsh cannot load `libGLU.so.1`, ask your administrator for `libglu1-mesa` and rerun the doctor. On Windows, if Git reports “Filename too long”, set `UV_CACHE_DIR` to a short writable path for both installation and client startup.

Both Python packages use version `0.1.0a7`. The installation command adds CalculiX separately. This experimental release requires engineering review before you rely on simulation results.

If a command fails, use Settings or [report what happened](https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml). GitHub issues are public. Leave out confidential geometry and project details.
