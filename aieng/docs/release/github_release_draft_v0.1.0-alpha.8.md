## Check a STEP edit under load

- Select a bore in the workbench and ask your agent to widen it. Reopening the project restores the shared target when it is still current.
- Preview the diameter change and check whether a pin clears the full depth before saving.
- Export the saved STEP with a measured change list. The list covers the features the comparison could verify.
- Reopen the project to check which geometry and loads each solver result used.

In the [four-hole plate trial](https://github.com/armpro24-blip/cad-cae-copilot/issues/960#issuecomment-8179463507), one bore grew from 4.0 to 4.4 mm. The original mesh used to stop the comparison. The workbench now retries with Netgen when eligible and checks the boundary and element quality again. Both versions solved under 100 N of tension.

Across seven parts, one pair solved at the original mesh size. Choosing a finer size for each remaining pair brought the total to five. Two still failed the mesh check. A successful solve alone cannot establish stress convergence or certify a design.

## Install this alpha

Send your agent this request:

```text
Follow https://github.com/armpro24-blip/cad-cae-copilot/blob/v0.1.0-alpha.8/INSTALL.md
Pin both Git dependencies to v0.1.0-alpha.8. Use uvx --python 3.12 for both the doctor and registration. Open the browser workbench.
```

Both Python packages use version `0.1.0a8`. The installation command adds CalculiX separately. On Windows, use a short writable `UV_CACHE_DIR` for installation and client startup if Git reports “Filename too long”. On Ubuntu, if Gmsh cannot load `libGLU.so.1`, ask your administrator for `libglu1-mesa` and rerun the doctor.

[Report a problem](https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml) without including confidential files or project details. GitHub issues are public.
