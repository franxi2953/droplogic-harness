FROM node:22-bookworm-slim AS node
FROM python:3.13-slim-bookworm
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
# Versions are fixed: record and test harness upgrades deliberately.
RUN npm install -g @openai/codex@0.155.1 @anthropic-ai/claude-code@2.1.277 && npm cache clean --force
# Scientific reports may be delivered as Markdown or as a compiled LaTeX PDF.
RUN apt-get update && apt-get install -y --no-install-recommends bash ca-certificates git build-essential fonts-dejavu-core poppler-utils latexmk texlive-latex-base texlive-latex-recommended texlive-fonts-recommended texlive-science && rm -rf /var/lib/apt/lists/*
RUN pdflatex --version >/dev/null && latexmk --version >/dev/null
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY . /opt/researcher/researcher
RUN useradd --create-home --uid 1000 --shell /bin/bash researcher
ENV PYTHONPATH=/opt/researcher PYTHONUNBUFFERED=1 MPLBACKEND=Agg RESEARCHER_CONTAINER=1 HOME=/home/researcher
WORKDIR /runs
EXPOSE 8790
ENTRYPOINT ["python", "-m", "researcher.bootstrap"]
CMD ["python", "-m", "researcher.service"]
