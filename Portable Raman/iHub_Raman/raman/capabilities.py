"""Public iHub capability names and their Campaign Builder operations."""

# The shared iHub registry identifies services by name across projects.
# The unqualified globus-transfer service belongs to EBL.
RAMAN_SERVICE = "portable-raman"
TRANSFER_SERVICE = "raman-globus-transfer"

CAPABILITIES = {
    "Portable_Raman": frozenset({"open_controller", "auto_focus"}),
    "Globus_Transfer": frozenset({"globus_transfer"}),
}
