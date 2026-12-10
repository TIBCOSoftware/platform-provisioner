#
# Copyright 2025 Cloud Software Group, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

#---------------------------------------------------------------------------------------------
# BUILD AWSCLI V2 offical doc:
# https://docs.aws.amazon.com/cli/latest/userguide/getting-started-source-install.html#source-getting-started-install-workflows-alpine
# release notes: https://raw.githubusercontent.com/aws/aws-cli/v2/CHANGELOG.rst

FROM python:3.12.11-alpine3.22 AS builder-aws
ARG AWS_CLI_VERSION
ENV AWS_CLI_VERSION=${AWS_CLI_VERSION:-"2.42.3"}

# Install build dependencies
RUN apk add --no-cache \
    curl \
    make \
    cmake \
    gcc \
    g++ \
    libc-dev \
    libffi-dev \
    openssl-dev \
    && curl https://awscli.amazonaws.com/awscli-${AWS_CLI_VERSION}.tar.gz | tar -xz \
    && cd awscli-${AWS_CLI_VERSION} \
    && ./configure --prefix=/opt/aws-cli/ --with-download-deps \
    && make \
    && make install

#---------------------------------------------------------------------------------------------
# install Azure CLI
# https://github.com/Azure/azure-cli/issues/19591
# https://github.com/Azure/azure-cli/releases
# https://learn.microsoft.com/en-us/cli/azure/run-azure-cli-docker?view=azure-cli-latest

FROM python:3.12.11-alpine3.22 AS builder-azure
ARG AZURE_CLI_VERSION
ENV AZURE_CLI_VERSION=${AZURE_CLI_VERSION:-"2.93.0"}
WORKDIR /azure
RUN apk add --no-cache --update python3 py3-pip && \
    apk add --no-cache --update --virtual=build gcc musl-dev python3-dev libffi-dev openssl-dev cargo make && \
    python -m venv .venv && .venv/bin/pip install -U pip && \
    .venv/bin/pip --no-cache-dir install azure-cli==${AZURE_CLI_VERSION} && \
    find / -name __pycache__ | xargs -r rm -rf

#---------------------------------------------------------------------------------------------
# pi coding agent for AI pipeline-failure analysis, built on the same Alpine release as the runtime image
# https://www.npmjs.com/package/@earendil-works/pi-coding-agent

# npm runs natively on the build platform (node under QEMU crashed in CI with "uncaught target signal 4");
# the target's platform binaries (esbuild, pi-tui prebuilds) are selected by --cpu/--os/--libc instead.
FROM --platform=$BUILDPLATFORM node:22-alpine3.22 AS builder-pi
ARG PI_VERSION
ARG TARGETARCH
ENV PI_VERSION=${PI_VERSION:-"1.0.0"}
RUN case "${TARGETARCH}" in \
        amd64) NPM_CPU=x64 ;; \
        arm64) NPM_CPU=arm64 ;; \
        *) echo "unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
    esac && \
    npm install -g --omit=dev --ignore-scripts --no-audit --no-fund --os=linux --cpu="${NPM_CPU}" --libc=musl "@earendil-works/pi-coding-agent@${PI_VERSION}"

#---------------------------------------------------------------------------------------------
# actual run time docker image
FROM alpine:3.22

LABEL maintainer="cloud@tibco.com"
# labels see: https://github.com/opencontainers/image-spec/blob/56fb7838abe52ee259e37ece4b314c08bd45997f/annotations.md#annotations
LABEL org.opencontainers.image.title="platform-provisioner"
LABEL org.opencontainers.image.description="This provide basic tools for platform provisioner pipelines."
LABEL org.opencontainers.image.source="https://github.com/TIBCOSoftware/tp-helm-charts"
LABEL org.opencontainers.image.vendor="Cloud Software Group"

ARG TARGETOS TARGETARCH

# base packages
RUN apk add --no-cache --upgrade coreutils util-linux gettext bash gcompat curl wget envsubst jq \
        openssl openssh git python3 yq kubectl helm postgresql-client docker-cli && rm -rf /var/cache/apk/*

# COPY AWSCLI V2 to BASE_IMAGE
COPY --from=builder-aws /opt/aws-cli/ /opt/aws-cli/
RUN ln -s /opt/aws-cli/bin/aws /usr/local/bin/aws && \
    aws --version

# eksctl https://github.com/eksctl-io/eksctl/releases
ARG EKSCTL_VERSION
ENV EKSCTL_VERSION=${EKSCTL_VERSION:-"v0.232.0"}
RUN CMD_NAME=eksctl && \
    curl --silent --location "https://github.com/eksctl-io/eksctl/releases/download/${EKSCTL_VERSION}/${CMD_NAME}_$(uname -s)_${TARGETARCH}.tar.gz" | tar xz -C /tmp && \
    chmod +x /tmp/${CMD_NAME} && mv /tmp/${CMD_NAME} /usr/local/bin/${CMD_NAME}-${EKSCTL_VERSION} && \
    ln -sf /usr/local/bin/${CMD_NAME}-${EKSCTL_VERSION} /usr/local/bin/${CMD_NAME} && \
    ${CMD_NAME} version

# aws ecr credentials helper
# https://github.com/awslabs/amazon-ecr-credential-helper/releases
ARG ECR_LOGIN_VERSION
ENV ECR_LOGIN_VERSION=${ECR_LOGIN_VERSION:-"0.13.0"}
RUN CMD_NAME=docker-credential-ecr-login && \
    curl --silent --location "https://amazon-ecr-credential-helper-releases.s3.us-east-2.amazonaws.com/${ECR_LOGIN_VERSION}/${TARGETOS}-${TARGETARCH}/docker-credential-ecr-login" -o /tmp/${CMD_NAME} && \
    chmod +x /tmp/${CMD_NAME} && mv /tmp/${CMD_NAME} /usr/local/bin/${CMD_NAME}-${ECR_LOGIN_VERSION} && \
    ln -sf /usr/local/bin/${CMD_NAME}-${ECR_LOGIN_VERSION} /usr/local/bin/${CMD_NAME} && \
    ${CMD_NAME} -v

# COPY azure cli to BASE_IMAGE
COPY --from=builder-azure /azure /azure
RUN ln -s /usr/bin/python3 /usr/local/bin/python && ln -s /azure/.venv/bin/az /usr/local/bin/az && \
    az version

# Azure CLI Bicep https://github.com/Azure/bicep/releases
ARG AZURE_CLI_BICEP_VERSION
ENV AZURE_CLI_BICEP_VERSION=${AZURE_CLI_BICEP_VERSION:-"v0.49.2"}
# aks-preview and AZURE_CLI_VERSION MUST be a compatible pair. `az aks create` unpacks the
# ACNS tuple returned by the extension; a mismatch fails with e.g.
# "ValueError: too many values to unpack (expected 3)". core 2.93.0 + aks-preview 22.0.0b17
# are a verified pair (both use the 4-tuple get_acns_enablement_with_perf form). Pin the
# extension and do NOT `az extension update` (pulls latest). When bumping AZURE_CLI_VERSION,
# bump AKS_PREVIEW_VERSION to a matching version too.
ARG AKS_PREVIEW_VERSION
ENV AKS_PREVIEW_VERSION=${AKS_PREVIEW_VERSION:-"22.0.0b17"}
RUN echo "AZURE_CLI_BICEP_VERSION=${AZURE_CLI_BICEP_VERSION} AKS_PREVIEW_VERSION=${AKS_PREVIEW_VERSION}" && \
    az --version && \
    az bicep install --version ${AZURE_CLI_BICEP_VERSION} && \
    az extension add --name aks-preview --version ${AKS_PREVIEW_VERSION}

# gcloud cli https://cloud.google.com/sdk/docs/release-notes
ARG CLOUD_SDK_VERSION
ENV CLOUD_SDK_VERSION=${CLOUD_SDK_VERSION:-"594.0.1"}
ENV PATH=/google-cloud-sdk/bin:$PATH
RUN if [ `uname -m` = 'x86_64' ]; then echo -n "x86_64" > /tmp/arch; else echo -n "arm" > /tmp/arch; fi;
RUN ARCH=`cat /tmp/arch` && \
    curl -O https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/google-cloud-cli-${CLOUD_SDK_VERSION}-linux-${ARCH}.tar.gz && \
    tar xzf google-cloud-cli-${CLOUD_SDK_VERSION}-linux-${ARCH}.tar.gz && \
    rm google-cloud-cli-${CLOUD_SDK_VERSION}-linux-${ARCH}.tar.gz && \
    export CLOUDSDK_CORE_DISABLE_PROMPTS=1 && \
    gcloud components install beta gke-gcloud-auth-plugin && \
    gcloud config set core/disable_usage_reporting true && \
    gcloud config set component_manager/disable_update_check true && \
    gcloud config set metrics/environment docker_image_alpine && \
    gcloud --version

# cue for yaml validation https://github.com/cue-lang/cue/releases
ARG CUE_VERSION
ENV CUE_VERSION=${CUE_VERSION:-"v0.18.0"}
RUN CMD_NAME=cue && \
    curl --silent --location "https://github.com/cue-lang/cue/releases/download/${CUE_VERSION}/${CMD_NAME}_${CUE_VERSION}_${TARGETOS}_${TARGETARCH}.tar.gz" | tar xz -C /tmp && \
    chmod +x /tmp/${CMD_NAME} && mv /tmp/${CMD_NAME} /usr/local/bin/${CMD_NAME}-${CUE_VERSION} && \
    ln -sf /usr/local/bin/${CMD_NAME}-${CUE_VERSION} /usr/local/bin/${CMD_NAME} && \
    ${CMD_NAME} version

# for pipeline compatibility
RUN ln -sf /usr/bin/yq /usr/local/bin/yq4

# The following are for recipe meta.tools compatibility
# yq 4 utility https://github.com/mikefarah/yq/releases
ARG YQ_VERSION_440
ENV YQ_VERSION_440=${YQ_VERSION_440:-"v4.54.3"}
RUN CMD_NAME=yq && \
    curl -sSLo /usr/local/bin/${CMD_NAME}-4.40 "https://github.com/mikefarah/${CMD_NAME}/releases/download/${YQ_VERSION_440}/${CMD_NAME}_${TARGETOS}_${TARGETARCH}" && \
    chmod +x /usr/local/bin/${CMD_NAME}-4.40

# vcluster for vcluster https://github.com/loft-sh/vcluster/releases
ARG VCLUSTER_VERSION=v0.38.0
RUN export CMD_NAME=vcluster && \
    curl --silent --location -o /tmp/${CMD_NAME} "https://github.com/loft-sh/vcluster/releases/download/${VCLUSTER_VERSION}/${CMD_NAME}-${TARGETOS}-${TARGETARCH}" && \
    chmod +x /tmp/${CMD_NAME} && mv /tmp/${CMD_NAME} /usr/local/bin/${CMD_NAME}-${VCLUSTER_VERSION} && \
    ln -sf /usr/local/bin/${CMD_NAME}-${VCLUSTER_VERSION} /usr/local/bin/${CMD_NAME} && \
    ${CMD_NAME} version

# helm https://github.com/helm/helm/releases
ARG HELM_VERSION_319
ENV HELM_VERSION_319=${HELM_VERSION_319:-"v3.19.5"}
RUN CMD_NAME=helm && \
    curl -sL "https://get.helm.sh/${CMD_NAME}-${HELM_VERSION_319}-${TARGETOS}-${TARGETARCH}.tar.gz" | tar xz -C /tmp && \
    chmod +x /tmp/${TARGETOS}-${TARGETARCH}/${CMD_NAME} && mv -f /tmp/${TARGETOS}-${TARGETARCH}/${CMD_NAME} /usr/local/bin/${CMD_NAME}-3.19 && \
    ln -sf /usr/local/bin/${CMD_NAME}-3.19 /usr/local/bin/helm

# helm https://github.com/helm/helm/releases
ARG HELM_VERSION_404
ENV HELM_VERSION_404=${HELM_VERSION_404:-"v4.0.5"}
RUN CMD_NAME=helm && \
    curl -sL "https://get.helm.sh/${CMD_NAME}-${HELM_VERSION_404}-${TARGETOS}-${TARGETARCH}.tar.gz" | tar xz -C /tmp && \
    chmod +x /tmp/${TARGETOS}-${TARGETARCH}/${CMD_NAME} && mv -f /tmp/${TARGETOS}-${TARGETARCH}/${CMD_NAME} /usr/local/bin/${CMD_NAME}-4.0

# kubectl https://kubernetes.io/releases/
# 1.35 is the image default: recipes that pin no version get it, it matches the
# clusters these recipes target, and it stays inside kubectl's +/-1 skew for
# 1.35/1.36/1.37.
ARG KUBECTL_VERSION_135
ENV KUBECTL_VERSION_135=${KUBECTL_VERSION_135:-"v1.35.10"}
RUN CMD_NAME=kubectl && \
    curl -sLO https://dl.k8s.io/release/${KUBECTL_VERSION_135}/bin/${TARGETOS}/${TARGETARCH}/${CMD_NAME} && \
    chmod +x ./${CMD_NAME} && mv -f ./${CMD_NAME} /usr/local/bin/${CMD_NAME}-1.35 && \
    ln -sf /usr/local/bin/${CMD_NAME}-1.35 /usr/local/bin/kubectl

ARG KUBECTL_VERSION_136
ENV KUBECTL_VERSION_136=${KUBECTL_VERSION_136:-"v1.36.6"}
RUN CMD_NAME=kubectl && \
    curl -sLO https://dl.k8s.io/release/${KUBECTL_VERSION_136}/bin/${TARGETOS}/${TARGETARCH}/${CMD_NAME} && \
    chmod +x ./${CMD_NAME} && mv -f ./${CMD_NAME} /usr/local/bin/${CMD_NAME}-1.36

ARG KUBECTL_VERSION_137
ENV KUBECTL_VERSION_137=${KUBECTL_VERSION_137:-"v1.37.2"}
RUN CMD_NAME=kubectl && \
    curl -sLO https://dl.k8s.io/release/${KUBECTL_VERSION_137}/bin/${TARGETOS}/${TARGETARCH}/${CMD_NAME} && \
    chmod +x ./${CMD_NAME} && mv -f ./${CMD_NAME} /usr/local/bin/${CMD_NAME}-1.37

# OpenShift CLI
ARG OC_VERSION
ENV OC_VERSION=${OC_VERSION:-"4.18.26"}
RUN if [ "${TARGETARCH}" == "arm64" ]; then \
        curl --silent --location "https://mirror.openshift.com/pub/openshift-v4/clients/ocp/${OC_VERSION}/openshift-client-$(uname -s | awk '{print tolower($0)}')-${TARGETARCH}-${OC_VERSION}.tar.gz" | tar xz -C /tmp; \
    else \
        curl --silent --location "https://mirror.openshift.com/pub/openshift-v4/clients/ocp/${OC_VERSION}/openshift-client-$(uname -s | awk '{print tolower($0)}')-${OC_VERSION}.tar.gz" | tar xz -C /tmp; \
    fi && \
    chmod +x /tmp/oc && mv -f /tmp/oc /usr/local/bin/oc && \
    oc version --client=true

# Node.js (>= 22.19 for pi) and GNU grep / gawk in /opt/ai-analysis/bin only; default grep / awk stay busybox
RUN apk add --no-cache 'nodejs>=22.19' grep gawk && \
    mkdir -p /opt/ai-analysis/bin && \
    mv /bin/grep /opt/ai-analysis/bin/grep && \
    mv /usr/bin/gawk /opt/ai-analysis/bin/gawk && \
    ln -s gawk /opt/ai-analysis/bin/awk && \
    rm -f /bin/egrep /bin/fgrep /usr/bin/awk /usr/bin/gawk-5.* && \
    for a in /bin/grep /bin/egrep /bin/fgrep /usr/bin/awk; do ln -s /bin/busybox "$a"; done && \
    for a in grep egrep fgrep awk; do test "$(readlink -f "$(command -v "$a")")" = /bin/busybox || { echo "default $a is not busybox" >&2; exit 1; }; done && \
    ! command -v gawk && \
    /opt/ai-analysis/bin/grep --version | head -n 1 | grep -q 'GNU grep' && \
    /opt/ai-analysis/bin/awk --version | head -n 1 | grep -q 'GNU Awk' && \
    node --version

# COPY pi coding agent to BASE_IMAGE
ARG PI_VERSION
ENV PI_VERSION=${PI_VERSION:-"1.0.0"}
COPY --from=builder-pi --chown=0:0 /usr/local/lib/node_modules/@earendil-works /usr/local/lib/node_modules/@earendil-works
RUN ln -s ../lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js /usr/local/bin/pi && \
    test "$(pi --version)" = "${PI_VERSION}" && \
    rm -rf /tmp/node-compile-cache

CMD ["/bin/bash"]
