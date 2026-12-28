FROM alpine

RUN apk -U --no-cache add python3 && \
    adduser -D -H -u 10001 spidertrap && \
    mkdir -p /spidertrap /log /geoip && \
    chown spidertrap /log && chmod 755 /geoip

COPY spidertrap.py /spidertrap/

WORKDIR /spidertrap
USER spidertrap

ENV PYTHONUNBUFFERED=1 \
    SPIDERTRAP_PORT=8080

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python3", "spidertrap.py", "--healthcheck"]
STOPSIGNAL SIGTERM
CMD ["python3", "spidertrap.py"]
