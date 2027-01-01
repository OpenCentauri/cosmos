DESCRIPTION = "OpenCentauri Boot Logos"
LICENSE = "GPL-3.0-only"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/GPL-3.0-only;md5=c79ff39f19dfec6d293b95dea7b07891"

PACKAGE_ARCH = "${MACHINE_ARCH}"

SRC_URI = " \
    file://bootlogo.bmp \
    file://magic.bin \
"

SRC_URI:append:centauri-carbon-2 = " \
    file://bootlogo_large.bmp \
"

S = "${UNPACKDIR}"

do_install() {
    install -d ${D}/boot-resource
    install -m 0644 ${S}/bootlogo.bmp ${D}/boot-resource/bootlogo.bmp
    install -m 0644 ${S}/magic.bin ${D}/boot-resource/magic.bin
}

do_install:append:centauri-carbon-2() {
    install -m 0644 ${S}/bootlogo_large.bmp ${D}/boot-resource/bootlogo_large.bmp
}

FILES:${PN} = " \
    /boot-resource/bootlogo.bmp \
    /boot-resource/magic.bin \
"

FILES:${PN}:append:centauri-carbon-2 = " \
    /boot-resource/bootlogo_large.bmp \
"
