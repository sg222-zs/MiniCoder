# The deb in a system without Python, on a display that nobody sees. From desktop/:
#   cp target/release/bundle/deb/*.deb tests/app.deb && docker build -t try tests && docker run --rm try
FROM ubuntu:24.04
COPY app.deb /tmp/
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends /tmp/app.deb xvfb dbus procps > /dev/null
RUN ! command -v python3 && useradd -m me && mkdir /home/me/project && chown me /home/me/project
COPY installed.sh /
USER me
WORKDIR /home/me/project
CMD ["dbus-run-session", "bash", "/installed.sh"]
