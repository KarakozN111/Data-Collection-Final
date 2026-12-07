FROM apache/airflow:3.0.2

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

USER root
RUN /home/airflow/.local/bin/playwright install-deps chromium \
    && mkdir -p /opt/pw-browsers && chmod -R a+rwX /opt/pw-browsers

USER airflow
RUN playwright install chromium