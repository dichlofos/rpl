.PHONY: run test test-js check migrate superuser

JS ?= node

run:
	python manage.py runserver

test:
	python manage.py test

test-js:
	$(JS) tests/js/track-interval.test.mjs
	$(JS) tests/js/track-anomalies.test.mjs
	$(JS) tests/js/group-batch.test.mjs
	$(JS) tests/js/track-simplify.test.mjs
	$(JS) tests/js/track-elevation.test.mjs
	$(JS) tests/js/track-geometry.test.mjs
	$(JS) tests/js/lrpl-review.test.mjs
	$(JS) tests/js/lrpl-annotations.test.mjs
	$(JS) tests/js/lrpl-photo-caption.test.mjs
	$(JS) tests/js/lrpl-map-context.test.mjs

check:
	python manage.py check

migrate:
	python manage.py migrate

superuser:
	python manage.py createsuperuser
