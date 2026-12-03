# Run by 3D Slicer at startup (env SLICERRC points here). Starts the NESOMIC loader, which receives
# "load this DICOM study" requests from the session hub. A failure must never stop Slicer.
try:
    import sys
    sys.path.insert(0, "/opt/nesomic")
    import nesomic_loader
    nesomic_loader.start()
except Exception as _e:
    print(f"nesomic-loader not started: {_e}")

# A user's own ~/.slicerrc.py still runs
import os as _os
_user_rc = _os.path.expanduser("~/.slicerrc.py")
if _os.path.isfile(_user_rc):
    exec(open(_user_rc).read())
