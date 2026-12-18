ARG BASE_IMAGE="ubuntu-desktop:latest"
FROM $BASE_IMAGE

# Stable release. The id is the one https://download.slicer.org/download?os=linux&stability=release
# redirects to; bump both together.
ARG SLICER_VERSION="5.12.4"
ARG SLICER_DOWNLOAD_URL="https://download.slicer.org/bitstream/6aa1beb7ce9de556d3010204"

USER root

ENV HOME=/home/kasm-default-profile
ENV STARTUPDIR=/dockerstartup
ENV INST_SCRIPTS=$STARTUPDIR/install
ENV NVIDIA_DRIVER_CAPABILITIES=graphics,compat32,utility,compute
WORKDIR $HOME

######### Customize Container Here ###########

# Install Slicer 3D
ENV SLICER_VERSION=$SLICER_VERSION
COPY ./install_slicer.sh $INST_SCRIPTS/slicer/
RUN bash $INST_SCRIPTS/slicer/install_slicer.sh && rm -rf $INST_SCRIPTS/slicer/
COPY --chmod=755 ./slicer-launcher.sh /usr/bin/slicer

# The session file server (port 8085, the hub's "File manager") is nesodav, installed in the base image
# (/opt/nesodav) and started by custom_startup.sh. EasyDAV (Python 2) was dropped with Ubuntu 24.04 (image 3.0).
RUN apt-get -y update \
    && apt-get -y install curl \
    && apt-get clean

# Scenes, DICOM database and file dialogs start in Documents, the only directory that persists
COPY ./Slicer.ini $HOME/.config/slicer.org/Slicer.ini

# NESOMIC loader: receives "load this DICOM study" from the session hub (port 2016, see
# nesomic/nesomic_loader.py). A .slicerrc.py in Slicer's home folder runs first, before ~/.slicerrc.py
# (which it then runs too).
COPY ./nesomic/nesomic_loader.py /opt/nesomic/nesomic_loader.py
COPY ./nesomic/slicerrc.py /slicer/.slicerrc.py
ENV NESOMIC_LOADER_PORT=2016
EXPOSE 2016

# Custom startup script
COPY ./custom_startup.sh $STARTUPDIR/custom_startup.sh
RUN chmod 755 $STARTUPDIR/custom_startup.sh

# Update the desktop environment to be optimized for a single application
RUN cp $HOME/.config/xfce4/xfconf/single-application-xfce-perchannel-xml/* $HOME/.config/xfce4/xfconf/xfce-perchannel-xml/
RUN cp /usr/share/extra/backgrounds/bg_kasm.png /usr/share/extra/backgrounds/bg_default.png
RUN apt-get remove -y xfce4-panel

######### End Customizations ###########

RUN chown 1000:0 $HOME

ENV HOME=/home/kasm-user
WORKDIR $HOME
RUN mkdir -p $HOME && chown -R 1000:0 $HOME

USER 1000