.PHONY: install test

install:
	./install.sh

test:
	bash -n install.sh install-claude.sh bin/codex bin/claude tests/test_install.sh
	python3 -m unittest discover -v -s tests -p 'test_*.py'
	bash tests/test_install.sh
