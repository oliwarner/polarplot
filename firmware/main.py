# main.py - runs the plotter server on every power-up. If the server stops (e.g. the motor supply
# was off at boot and the drivers did not answer) it waits a few seconds and starts it again. If a
# freshly updated server crashes, it rolls the update back and restarts (see fwsafe.py).
# Installed over USB only.
import sys
import time

import fwsafe

while True:
    try:
        import server
        server.main()
    except KeyboardInterrupt:
        raise
    except Exception as e:
        print("server stopped:", e)
        sys.print_exception(e)
        if fwsafe.pending() is not None:
            fwsafe.rollback("the new firmware crashed: %s" % e)
            import machine
            machine.reset()
    sys.modules.pop("server", None)
    sys.modules.pop("agent", None)
    time.sleep(5)
