<img width="688" height="384" alt="image" src="https://github.com/user-attachments/assets/18686f2d-dab3-4c92-ae3c-e20a10dc7862" />



## What is COSMOS?
Open source firmware for the Elegoo Centauri Carbon based on Klipper/Kalico that grants full control over the hardware.

_For detailed technical and build information [See development info](./Development.md)_

> [!CAUTION]
>  **Stop: Before you add any plugins**
> 
> The stock mainboard is extremely resource limited and there is currently very little overhead to run any plugins, packages, or features not in standard Klipper/Kalico. Do not attempt to install others unless you _really_ know what you are doing!

## What does COSMOS get me that the stock firmware or OC doesn't?
- Ability to directly enter gcode commands in webui console and calibrate from the webui
- Ability to view the bed mesh in the webui
- Display input shaper data and compare how mods effect achievable acceleration
- Ability to level the bed at other temperatures which will give much better ABS first layers since you don't need to worry about bed warp if you level at temp
- Store as many bed meshes as you'd like and automatically the appropriate mesh in start gcode for any combination of build plate and bed temp.
- Better leveling scripts that increase accuracy
- See fan RPM in the webUI
- Directly set exhaust fan speed
- Ability to add an aftermarket AMS (see this [repository](https://github.com/shawn-makes-stuff/cosmoace-integration) for information on ancubic ACE integration on COSMOS)
- Full control over I/O pins- this should make it possible repurpose model fan - tachometer pin for a toolhead filament detector
- Ability control and dim the toolhead led for those that have added it, from webui and printer screen
- Dimming control on the main light
- Additionally all the major benefits of OC V3.0 (eliminating excessive outgoing traffic, homing changes to increase cable durability, fixed mid-print fan control)

## Sounds great but what's the catch?
COSMOS is stable enough for everyday printing, but it is still actively developed. Functionality can change between releases, and newer features have been tested less than the rest of the firmware. 

Read [the changelogs](https://github.com/OpenCentauri/cosmos/releases) before updating, and report anything you run into, since feedback and bug reports help the dev team polish the firmware!
## Do I need any additional hardware to run COSMOS?
No, COSMOS runs entirely on the stock hardware and no additional boards or equipment is required other than a flash drive 
## How do I install COSMOS?
Full, up-to-date instructions are in the [install guide on the OpenCentauri docs](https://docs.opencentauri.cc/klipper-conversion/cosmos/install/). The process differs by printer.

### Centauri Carbon 1
- Extract the `install_opencentauri` folder from the [OpenCentauri installer](https://github.com/OpenCentauri/oc-installer/releases/latest/download/oc-installer.zip) to a FAT32 USB drive.
   - For an offline install, also place the COSMOS [`update.swu`](https://github.com/OpenCentauri/cosmos/releases/latest/download/update.swu) in the `install_opencentauri` folder.
- On the printer, open the `install_opencentauri` folder on the USB drive, touch and hold `IMPORT_ME_DO_NOT_PRINT`, then tap `Import`.
- Choose `Install OpenCentauri` > `Install COSMOS (Online)`, or `Install OpenCentauri From USB` for an offline install.
- Use the [OpenCentauri COSMOS OrcaSlicer profile for CC1](https://cloud.orcaslicer.com/b/3fad3c38f25f), required for COSMOS 26.07.0 and later.

### Centauri Carbon 2 / Centauri 2
> The touch-and-hold import method does **not** work on these printers.

- Download the `cc2_eeb001_*.zip.sig` (Centauri Carbon 2) or `c2_eeb001_*.zip.sig` (Centauri 2) file from the [latest release](https://github.com/OpenCentauri/cosmos/releases/latest).
- Put it on a FAT32 USB drive and install it from the printer's offline updates menu.
- Back up `ELEGOO.txt` from the USB drive and keep it somewhere safe.
- Use the [OpenCentauri COSMOS OrcaSlicer profile for CC2](https://cloud.orcaslicer.com/b/331b32d95aab), required for COSMOS 26.10.0 and later.

On every printer, run `CHECK_CALIBRATION` > `Calibrate All` before your first print. See the install guide for details.

## How long does it take to install COSMOS?
The above process takes <5 minutes to prepare if you already have OC installed, however the first boot after install will take longer than usual because new firmware is being flashed to the toolhead and bed boards. This usually takes 5-10 minutes.

## How do I uninstall COSMOS?
There is a button in the COSMOS main menu that allows you to revert your printer to the stock firmware.

## Does installing COSMOS break my printers warranty?
While we cannot say with certainty what elegoo's position is we have not heard of any reports of customers being denied warranty services and part replacements after installing 3rd party firmware such as OpenCentauri.

## What do I do if I find a bug?
[Open an issue on GitHub](https://github.com/OpenCentauri/yocto-opencentauri/issues) and provide a brief description of what happened and the steps to reproduce it. Alternatively you can also drop by the #COSMOS_development channel on the [Opencentauri Discord server](https://discord.gg/t6Cft3wNJ3) to let us know.

## Will COSMOS be available for the Centauri Carbon 2?
Maybe, but developer efforts are focused on the CC1 for the time being

## Is COSMOS related to the OpenCentauri board?
No, the OpenCentauri board is another ongoing project to create a much more powerful drop in mainboard replacement for the Centauri Carbon. 

## Can I add a raspberrypi to offload work from the stock mainboard?

Not currently. The stock hardware is not very powerful and has limited memory which is why adding a pi or other SBC may interest some, however the primary focus of the project right now is to create stable firmware for the stock board.

## How can I support COSMOS development?
You can make a one time or monthly donation to [support the OpenCentauri project on our KoFi](https://ko-fi.com/opencentauri)


<img width="455" height="340" alt="image" src="https://github.com/user-attachments/assets/3719aa77-7d4c-46c4-bdc8-f78f7947ef2b" />

_Credit to Opencentauri Discord user notgut for logo design_

_Credit to Github user [shawn-makes-stuff](https://github.com/shawn-makes-stuff) for Demo print on CC1 and anycubic ACE multicolor print with COSMOS_
