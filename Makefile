.PHONY: check test

check: test

test:
	pytest -q
	./test_check_brother_printer
	./test_python_plugins
