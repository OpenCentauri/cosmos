DESCRIPTION = "Cosmos Base Image"
LICENSE = "GPL-3.0-only"

IMAGE_INSTALL = " \
    packagegroup-core-boot \
    packagegroup-base-wifi \
    ${CORE_IMAGE_EXTRA_INSTALL} \
"

IMAGE_LINGUAS = " "

inherit core-image

IMAGE_FEATURES += "ssh-server-dropbear"

CORE_IMAGE_EXTRA_INSTALL += "\
    os-release \
    usbutils \
    libgpiod \
    libgpiod-tools \
    kernel-modules \
    linux-firmware-rtl8821 \
    aic8800 \
    kalico \
    moonraker \
    addon \
    mainsail \
    fluidd \
    atomscreen \
    grumpyscreen \
    htop \
    i2c-tools \
    nano \
    devmem2 \
    efex \
    ustreamer \
    swupdate \
    u-boot-fw-utils \
    u-boot-env \
    zram \
    usb-automount \
    dev-by-id \
    psplash \
    opencentauri-bootlogos \
    swu-flasher \
    update-scripts \
    fbdoom \
    v4l-utils \
    iproute2 \
    chrony \
    afc \
    tmc-autotune \
    git \
    moonraker-timelapse \
"

CORE_IMAGE_EXTRA_INSTALL:append:centauri-carbon-2 = " \
    centauri-carbon-2-detect \
    boot-resource-mount \
"

INITRAMFS_IMAGE = "core-image-tiny-initramfs"
INITRAMFS_FSTYPES = "cpio.gz"
INITRAMFS_IMAGE_BUNDLE = "1"
