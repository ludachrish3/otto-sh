"""The images the lab bed's docker tests start or build on: the tests' one spelling of each.

Which daemon holds which image is ``scripts/bed/hosts.json`` (``images`` per host), and the
hosts' own setup pulls them: ``docker.sh start`` pulls what a daemon lacks, on a VM and in a
container alike. This module names only the images and imports nothing of the bed's scripts,
because a bed-half test imports it. ``tests/unit/scripts/test_bed_provision.py`` holds the file
to what the tests use, host by host: an image a test needs and the host lacks fails, and so does
an image no test uses.
"""

ALPINE = "alpine:3.20"
"""The base of the fixture projects' images, and the container the identity and cells run."""
CENTOS = "centos:7"
"""The old-userland container: the conformance cell and the tunnel e2e's oldos endpoint."""
UBUNTU = "ubuntu:22.04"
"""The container the docker terminal and nested app-shell e2es enter."""
