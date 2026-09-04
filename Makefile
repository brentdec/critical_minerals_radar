.PHONY: bootstrap check test lint run

bootstrap:
	python manage.py bootstrap_dev

check:
	python manage.py check
	python manage.py makemigrations --check --dry-run
	python manage.py doctor

test:
	python -m pytest -q

lint:
	python -m ruff check .

run:
	python manage.py runserver
