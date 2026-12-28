import os

# OpenCASCADE's default triangulation passed 20 GB on a plate with 2,500 holes;
# its Delabella option finished under 1 GB and matched it on ordinary parts.
# Read when a mesh is made, and inherited by the CAD runner subprocesses.
os.environ.setdefault("CSF_MeshAlgo", "delabella")
