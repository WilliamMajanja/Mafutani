FROM python:3.12-slim

# NautilusTrader worker (edge node). Heavy, so it is isolated from the
# stdlib-only app tree and only built where live execution runs.
WORKDIR /srv/Mafutani
COPY edge/requirements.txt /tmp/edge-requirements.txt
RUN pip install --no-cache-dir -r /tmp/edge-requirements.txt
EXPOSE 8041
CMD ["python", "services/nautilus/server.py", "--port", "8041"]
