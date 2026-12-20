"""HAL 9000 conversational agent package (Pipecat 1.x)."""

import os

# glibc sends the A and AAAA lookups for a hostname in parallel on one UDP socket; on
# HAL's network one of the two replies is routinely dropped, and every such lookup then
# stalls for the resolver's 5 s timeout. That was 5 s of dead air between the wake word
# and HAL reacting. "single-request-reopen" sends the two queries on separate sockets
# (measured on the Pi: is_online 5.1 s -> 0.13 s). Must be set before the first lookup.
os.environ.setdefault("RES_OPTIONS", "single-request-reopen")

__version__ = "2.0.0"
