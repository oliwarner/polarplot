# boot.py - runs first on every power-up.
# Counts boots and watches over a firmware update on trial (see fwsafe.py). Installed over USB only.
import fwsafe

fwsafe.boot()
