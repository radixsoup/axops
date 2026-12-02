# Third-party notices

Parts of `axops/profile.py` and `axops/protocol.py` are Python adaptations of protocol
definitions and logic in `enactic/openarm_can` at
`bfd4e52194aefe38389fa6e670be3738136facb9`.

Copyright 2025 Enactic, Inc.

Licensed under the Apache License, Version 2.0. See [LICENSE-openarm.txt](LICENSE-openarm.txt).
The adaptation extracts type limits, interprets observed messages, adds provenance and
uncertain-value reporting, and contains no OpenArm transport or motor-control implementation.
Source attribution and modifications are identified here and in the source files.
There was no upstream root NOTICE file in the reviewed checkout.

SocketCAN is the Linux kernel interface. can-utils and iproute2 are external programs
provided by the host. AXOPS uses their public command-line interfaces and does not
redistribute their code or binaries. No general license grant for the original AXOPS
project is assigned here. The upstream license applies to the upstream-derived portions.
