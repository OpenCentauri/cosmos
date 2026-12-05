FILESEXTRAPATHS:prepend := "${THISDIR}/files:"
SRC_URI += " \
    file://fstab \
    file://motd-opencentauri \
"

do_install:append() {
    install -d ${D}/user-resource
    install -d ${D}/user-resource/.tmp
    install -d ${D}/user-resource/gcodes
    install -d ${D}/board-resource
    install -d ${D}/boot-resource
    install -d ${D}/data
    install -d ${D}/data/overlay-etc
    install -m 0644 ${UNPACKDIR}/motd-opencentauri ${D}${sysconfdir}/motd
}

do_install:append:centauri-carbon-2() {
    install -d ${D}/opt/usr
    # fstab bind-mounts this directory before Klipper/Moonraker start.
    install -d ${D}/user-resource/logs
    install -d ${D}/mnt/private
    # Seed the FAT private partition without provisioned device credentials.
    printf ',,' > ${D}/mnt/private/ELEGOO.txt
    chmod 0644 ${D}/mnt/private/ELEGOO.txt
}
