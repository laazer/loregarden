"""The one spelling of a land verification's capacity-lease label.

The lease `land_verification._holding` books is how anyone outside that thread
learns a landing is in line or running its tests: `landing_status` reads it for
the ticket's phase, and `superseded_publish_invariant` reads it to find the
lease a superseded landing is still holding.

It lives here, importing nothing of loregarden's, because the invariant registry
needs the label and not the verifier: reading it off `land_verification` would
pull the capacity layer and the verifier itself into the registry's own import
(lg-milestone-that-3350).
"""

from __future__ import annotations

#: The gate transition a land verification's capacity lease is held under.
LAND_VERIFY_TRANSITION = "land-verify"

#: What `acquire_gate_capacity` writes in front of it on the lease's label.
LAND_VERIFY_LABEL_PREFIX = f"gates {LAND_VERIFY_TRANSITION} "
