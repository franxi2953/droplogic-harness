FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends bash ca-certificates git build-essential fonts-dejavu-core poppler-utils && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY . /opt/researcher/researcher
ENV PYTHONPATH=/opt/researcher PYTHONUNBUFFERED=1 MPLBACKEND=Agg RESEARCHER_CONTAINER=1
WORKDIR /runs
EXPOSE 8790
CMD ["python", "-m", "researcher.service"]
