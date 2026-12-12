FROM python:3.13-slim-bookworm AS download
ARG TARGETARCH
RUN python -c 'import urllib.request,hashlib,os; arch=os.environ["TARGETARCH"]; names={"amd64":("amd","d62c068f47161ba16a8f1965558ef8d552578b5575c4b97f773aedfc8fa61a42"),"arm64":("arm","9c28b39d6a0e1e36401d4e63cb103083a4fc4c171ae10bf4e14cf9d6272207a3")}; name,digest=names[arch]; data=urllib.request.urlopen("https://github.com/kirha-ai/opensas/releases/download/v0.9.1/opensas-v0.9.1-"+name).read(); assert hashlib.sha256(data).hexdigest()==digest; open("/opensas","wb").write(data)'
FROM ubuntu:22.04
COPY --from=download --chmod=755 /opensas /usr/local/bin/opensas
RUN useradd --uid 1000 --create-home sasworker
USER 1000:1000
WORKDIR /work
CMD ["opensas", "--help"]
