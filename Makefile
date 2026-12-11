.PHONY: install demo backfill daily transform forecast dashboard test clean

install:            ## install the pipeline, dashboard and test dependencies
	pip install -e ".[dashboard,dev]"

demo:               ## end-to-end run on synthetic sample data (no API key needed)
	python -m mandi demo

backfill:           ## load real CEDA CSVs placed in data/backfill/{prices,arrivals}/
	python -m mandi backfill --prices data/backfill/prices --arrivals data/backfill/arrivals

daily:              ## what GitHub Actions runs every evening
	python -m mandi daily

transform:
	python -m mandi transform

forecast:
	python -m mandi forecast

dashboard:
	streamlit run dashboard/app.py

test:
	pytest -q

clean:
	rm -rf data/*.duckdb dbt/target dbt/logs
