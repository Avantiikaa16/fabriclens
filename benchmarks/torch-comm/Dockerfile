FROM python:3.12-slim
RUN pip install --no-cache-dir numpy==2.* \
 && pip install --no-cache-dir torch==2.16.0 --index-url https://download.pytorch.org/whl/cpu
COPY bench.py /bench.py
USER 65534
ENTRYPOINT ["python", "/bench.py"]
