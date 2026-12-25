# Portable Raman deployment verification

Verified on the instrument workstation on December 21, 2026.

| Check | Result |
| --- | --- |
| [Private project](http://localhost:8080/hub/project/40141b93-9f9a-4925-91e1-b34b93fc10b5) | Launcher shows one online Portable_Raman capability |
| Campaign editor | New Campaign 1 lists only Portable Raman Broker and one instrument in Services. All four operations are visible. |
| Campaign routing | Four workflows and the original empty draft use broker 2. Existing workflow IDs were retained. |
| [Simulation](http://localhost:8080/hub/project/40141b93-9f9a-4925-91e1-b34b93fc10b5/02%20Raman%20Simulation.icmp) | COMPLETED on broker 2, run `56d7929a-14f4-4c28-8f53-56423386df09` |
| [Status](http://localhost:8080/hub/project/40141b93-9f9a-4925-91e1-b34b93fc10b5/01%20Raman%20Status.icmp) | COMPLETED on broker 2, run `94e4fe03-e0b2-4bce-85f6-869388f3cfdf` |
| Orchestrator | Both runs recorded `http://portable-raman-orchestrator:8000` |
| Data | Session `raman_20261221_135110_51a0fa28` has 4 point frames and 40 focus frames, with 2,048 samples in every frame. The CSV has 8,192 data rows. The completion record indicates simulation, with no motor serials or Globus receipt. |
| Local environment | The running Windows UI used the independent D-drive interpreter. All 105 offline tests passed. |
| PCL project | The original 20 Campaign files had matching contents before and after migration. The EBL services remained online. The original broker and orchestrator remained connected. |

This verification covers simulated acquisition and status queries. It does not validate real motion, laser exposure, physical autofocus or a live Globus transfer.
