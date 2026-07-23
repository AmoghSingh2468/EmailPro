.PHONY: install run worker test lint cover demo docker clean

install:
	pip install -r requirements-dev.txt

run:
	python manage.py serve

worker:
	python manage.py worker

test:
	python -m pytest tests -q

cover:
	python -m pytest tests --cov=. --cov-report=term-missing \
		--cov-report=html --cov-config=.coveragerc

lint:
	ruff check .

demo:
	python manage.py demo

docker:
	docker compose up --build

clean:
	rm -rf data __pycache__ .pytest_cache .ruff_cache htmlcov .coverage
	find . -name "__pycache__" -type d -exec rm -rf {} +
