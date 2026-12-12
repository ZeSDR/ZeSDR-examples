#
# Makefile: the examples' one Python environment, and their tests
#
# The targets, from the first a checkout needs:
#   make depend     protoc with its own .proto files and Python's venv
#                   (sudo apt, only what is missing), the ZeSDR submodule
#                   checked out, shallow, with the one submodule of its
#                   own that its Python needs (target/zynq-boot)
#   make venv       the Python environment .venv, shared by every example:
#                   ZeSDR's radio client (zesdr_client) built from the
#                   gateware release VERSION (default 0.1, downloaded once
#                   into ZeSDR/cache/gateware), requirements.txt, and the
#                   examples' common/ importable as `common`
#   make test       the tests on this computer (no board needed)
#   make clean      .venv deleted

VERSION  ?= 0.1
PACKAGES := protobuf-compiler libprotobuf-dev python3-venv

VENV     := .venv
PYTHON   := $(VENV)/bin/python
RELEASE  := $(CURDIR)/ZeSDR/cache/gateware
# The .pth that makes `import common` work wherever the environment is
# active: it names this repository's root. The environment's site-packages
# are asked of its Python by the shell, as the line that writes the .pth
# runs: make expands a recipe before its first line runs, when a fresh
# checkout's .venv does not exist yet.
SITE     = $$($(PYTHON) -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')

.PHONY: help depend venv test clean
.DEFAULT_GOAL := help

help:
	@sed -n '/^# The targets, from/,/^#   make clean/s/^# \{0,1\}//p' $(firstword $(MAKEFILE_LIST))

depend:
	@missing=$$(for p in $(PACKAGES); do dpkg-query -W -f='$${Status}\n' $$p 2>/dev/null | \
	    grep -q 'install ok installed' || echo $$p; done); \
	    if [ -n "$$missing" ]; then sudo apt-get install --no-install-recommends $$missing; \
	    else echo "every package the environment needs is installed" >&2; fi
	git submodule update --init --depth 1
	git -C ZeSDR submodule update --init --depth 1 target/zynq-boot

# ZeSDR's own `make venv` builds our environment (VENV=): its packages, the
# client's generated files and the .pth that puts zesdr_client on the path.
# Then the examples' own packages and their .pth.
venv:
	@test -f ZeSDR/Makefile -a -f ZeSDR/target/zynq-boot/requirements.txt || \
	    { echo "the ZeSDR submodule is missing: make depend" >&2; exit 1; }
	@test -f $(RELEASE)/zesdr-gateware-antsdr_e200-$(VERSION).tar.bz2 || \
	    $(MAKE) --no-print-directory -C ZeSDR gateware-download VERSION=$(VERSION)
	$(MAKE) --no-print-directory -C ZeSDR venv VENV=$(CURDIR)/$(VENV) VERSION=$(VERSION) \
	    ZESDR_RELEASE_PATH=$(RELEASE)
	$(PYTHON) -m pip install -q -r requirements.txt
	echo $(CURDIR) > "$(SITE)/zesdr-examples.pth"
	$(PYTHON) -c 'import zesdr_client, common' && echo "make venv: done; source $(VENV)/bin/activate" >&2

test:
	$(PYTHON) -m unittest discover -s tests -t .

clean:
	rm -rf $(VENV)
