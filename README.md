# BIDM Project

Late delivery analysis on the DataCo dataset. Everything for submission is in this folder, and the database is already built.

## Running the dashboard

Double-click `START_DSS.bat`. The first run takes a while because it downloads the libraries, then the browser opens on its own. Keep the command window open while you use it.

If the install fails, open CMD in this folder and run:

```
pip install -r requirements.txt
streamlit run app.py
```

## Files

- `app.py`: the Streamlit dashboard
- `etl_build_warehouse.py`: builds the warehouse from the raw data
- `olap_queries.sql`: the OLAP queries
- `BIDM_stages_4_5.ipynb`: the analysis and the data mining
- `dashboard.pbix`: the Power BI report, opens in Power BI Desktop
- `BIDM_report_DataCo.docx`: the report
- `BIDM_presentation_DataCo.pptx`: the slides
- `schema_diagram.png`: the schema diagram
- `warehouse_bidm.sqlite`: the database

## Data

DataCo SMART SUPPLY CHAIN FOR BIG DATA ANALYSIS, Mendeley Data, DOI 10.17632/8x2fvg2k6.5, CC BY 4.0.

The raw CSV is not in the folder because it is large. If you want to rebuild the warehouse, download it and put it in a folder called `dataco` next to the scripts.
