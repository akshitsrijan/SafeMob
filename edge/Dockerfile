# The car software on a Jetson. edge/jetson.sh picks BASE and builds this.
ARG BASE
FROM ${BASE}
RUN python3 -m pip install --no-cache-dir "websockets==13.1" "pyserial==3.5"
WORKDIR /safemob
ENV PYTHONPATH=/safemob/edge PYTHONUNBUFFERED=1
CMD ["python3", "-m", "safemob_edge"]
