# Chrome thật (có giao diện, chạy trên màn hình ảo) + noVNC để đăng nhập tay + dịch vụ gửi tin
FROM python:3.12-slim-bookworm
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 DISPLAY=:99
RUN apt-get update && apt-get install -y --no-install-recommends \
        wget ca-certificates xvfb x11vnc fluxbox novnc websockify supervisor procps \
        fonts-thai-tlwg fonts-noto-color-emoji fonts-dejavu-core \
    && wget -q -O /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && rm -rf /var/lib/apt/lists/* /tmp/chrome.deb
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY supervisord.conf /etc/supervisor/conf.d/browser.conf
COPY start-chrome.sh start-vnc.sh sender.py ./
RUN chmod +x start-chrome.sh start-vnc.sh
EXPOSE 6080 9000
CMD ["/usr/bin/supervisord", "-n", "-c", "/etc/supervisor/supervisord.conf"]
