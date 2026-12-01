FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm
# The base image ships a Yarn apt source with an expired signing key; it breaks apt-get update
# during feature installs (e.g. sshd). PayBrake does not use Yarn, so drop the source here.
RUN rm -f /etc/apt/sources.list.d/yarn.list
