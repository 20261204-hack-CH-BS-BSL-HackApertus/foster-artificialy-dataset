FROM docker.io/library/ubuntu@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

RUN . /etc/os-release && test "$VERSION_ID" = 24.04 && \
    apt-get update && apt-get install -y --no-install-recommends python3 && \
    rm -rf /var/lib/apt/lists/* && \
    install -d -m 0700 -o 65532 -g 65532 /output /state
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONSAFEPATH=1 PYTHONPATH=/opt/foster-dataset
WORKDIR /opt/foster-dataset
COPY invoice_schema.py ledger.py prepare.py review.py test_prepare.py test_review.py ./
RUN chmod 0444 ./*.py
USER 65532:65532
WORKDIR /tmp
RUN python3 -m unittest -v test_prepare test_review
CMD ["python3", "-m", "unittest", "-v", "test_prepare", "test_review"]
