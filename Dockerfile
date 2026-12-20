FROM python:3.14-slim
LABEL org.opencontainers.image.source="https://github.com/Owbird/Open-University-Knowledge-Dataset" \
      datahub.collector="true" \
      datahub.project="oukd" \
      datahub.role="crawler"
WORKDIR /app
COPY postgres/requirements.txt postgres/
COPY crawler/requirements.txt crawler/
# Subdomain discovery runs separately from the snapshot crawler.
RUN sed '/^subdomainx /d' crawler/requirements.txt > crawler/runtime.txt \
    && pip install --no-cache-dir -r crawler/runtime.txt \
    && useradd --create-home crawler
COPY crawler/ crawler/
COPY postgres/ postgres/
USER crawler
STOPSIGNAL SIGINT
ENTRYPOINT ["python", "-u", "crawler/crawl.py"]
