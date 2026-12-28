FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=Asia/Shanghai \
    HOME=/root \
    HERMES_HOME=/root/.hermes \
    ANSIBLE_CONFIG=/etc/hermes/inspect-ssh/ansible.cfg \
    PATH=/data/hermes/hermes-agent/.hermes/bin:/root/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

# 清华 Ubuntu 22.04 (jammy) 镜像源
RUN sed -i 's|http://archive.ubuntu.com/ubuntu/|http://mirrors.tuna.tsinghua.edu.cn/ubuntu/|g; s|http://security.ubuntu.com/ubuntu/|http://mirrors.tuna.tsinghua.edu.cn/ubuntu/|g' /etc/apt/sources.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        apt-transport-https \
        ca-certificates \
        gnupg \
        tzdata \
        bash \
        git \
        curl \
        wget \
        jq \
        openssh-client \
        ipmitool \
        iputils-ping \
        ansible \
        sudo \
        vim \
        less \
        dnsutils \
        net-tools \
        lftp \
        sshpass \
        libatomic1 \
        python3 \
        python3-pip \
        python3-venv \
        python-is-python3 \
        xvfb \
        xauth \
        fontconfig \
        libasound2 \
        libatk-bridge2.0-0 \
        libatk1.0-0 \
        libatspi2.0-0 \
        libcairo2 \
        libcups2 \
        libdbus-1-3 \
        libdrm2 \
        libgbm1 \
        libglib2.0-0 \
        libnspr4 \
        libnss3 \
        libpango-1.0-0 \
        libx11-6 \
        libxcb1 \
        libxcomposite1 \
        libxdamage1 \
        libxext6 \
        libxfixes3 \
        libxkbcommon0 \
        libxrandr2 \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# 预装容器终端脚本常用文档/表格/PDF Python 库（固化在镜像层，不依赖外部 venv-docker）
RUN pip3 install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple \
    uv \
    cryptography \
    Pillow \
    openpyxl \
    pandas \
    pypdf \
    pdfplumber \
    reportlab \
    pymupdf \
    defusedxml \
    lxml \
    python-pptx \
    python-docx \
    markitdown \
    pymysql \
    boto3 \
    pexpect \
    paramiko \
    redis

# 固化 SQLite 3.53.4 WAL-reset 修复库与 ldconfig 缓存（启动期无需再写 UpperDir）
COPY libsqlite3.so.3.53.4 /usr/local/lib/libsqlite3.so.3.53.4
RUN chmod 755 /usr/local/lib/libsqlite3.so.3.53.4 \
    && ln -sf libsqlite3.so.3.53.4 /usr/local/lib/libsqlite3.so.0 \
    && ln -sf libsqlite3.so.3.53.4 /usr/local/lib/libsqlite3.so \
    && echo '/usr/local/lib' > /etc/ld.so.conf.d/000-sqlite-fixed.conf \
    && ldconfig

# 固化 GitHub-only git 系统代理与内网集群巡检 SSH fallback 配置
COPY 90-westcloud-inspect.conf /etc/ssh/ssh_config.d/90-westcloud-inspect.conf
RUN chmod 644 /etc/ssh/ssh_config.d/90-westcloud-inspect.conf \
    && git config --system http.https://github.com.proxy "http://10.10.100.150:7890" \
    && mkdir -p \
        /etc/hermes/inspect-ssh \
        /run/ansible-cp \
        /data/hermes/cache \
        /data/hermes/tools \
        /data/hermes/installs \
        /data/hermes/hermes-agent \
        /data/hermes/inventory \
        /data/hermes/scripts

COPY entrypoint-fleet.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

WORKDIR /root
ENTRYPOINT ["/entrypoint.sh"]
