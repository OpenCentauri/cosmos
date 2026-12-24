require cosmos-image-base.bb
inherit extract-partition

DESCRIPTION = "Cosmos eMMC Image"
LICENSE = "GPL-3.0-only"

IMAGE_FSTYPES += "wic squashfs"
EXTRA_IMAGECMD:squashfs = "-comp lz4 -Xhc"

IMAGE_FEATURES += "read-only-rootfs overlayfs-etc"

WKS_FILES = "cosmos-${MACHINE}.wks.in"
WKS_FILE_DEPENDS += "squashfs-tools-native"

# Match the SWU installer's 8 KiB bootloader location. Both stock layouts
# fit in 16 GPT entries; Wic's default 128 entries would overlap that write.
# Run before image compression and bmap generation so all artifacts agree.
do_image_wic[depends] += "virtual/bootloader:do_deploy"

IMAGE_CMD:wic:append() {
    sgdisk --resize-table=16 "$out.wic"
    dd if="${DEPLOY_DIR_IMAGE}/${SPL_BINARY}" of="$out.wic" bs=1K seek=8 conv=notrunc
}

EXTRACT_PARTITION_LABELS = "bootA bootlogos"

OVERLAYFS_ETC_MOUNT_POINT = "/data"
OVERLAYFS_ETC_DEVICE:centauri-carbon-1 = "/dev/mmcblk0p10"
OVERLAYFS_ETC_DEVICE:centauri-carbon-2 = "/dev/mmcblk0p9"
OVERLAYFS_ETC_FSTYPE ?= "ext4"
OVERLAYFS_ETC_CREATE_MOUNT_DIRS = "0"
OVERLAYFS_ETC_INIT_TEMPLATE = "${FILE_DIRNAME}/files/overlayfs-etc-preinit.sh.in"
