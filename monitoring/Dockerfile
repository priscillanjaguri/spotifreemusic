FROM python:3.12-slim
WORKDIR /monitor
RUN --mount=type=cache,target=/root/.cache/pip pip install --timeout 180 --retries 8 "psycopg[binary]>=3.2,<4" requests prometheus-client mlflow-skinny==2.22.2 evidently==0.6.7 "numpy<2" "pandas<3" "scikit-learn<1.7" "pydantic<2.12"
COPY monitor.py .
CMD ["python", "-u", "monitor.py"]
