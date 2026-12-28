#!/usr/bin/env bash
# make_dvd.sh NAME LABEL SECONDS... makes a small unprotected test DVD, one title per number.
set -e
n=$1; l=$2; shift 2; rm -rf $n $n.iso; i=0; x="<dvdauthor><vmgm/><titleset><titles><video format=\"ntsc\" aspect=\"16:9\"/><audio lang=\"en\"/><audio lang=\"fr\"/>"
for d in "$@"; do i=$((i+1))
 ffmpeg -v error -y -f lavfi -i "testsrc2=s=720x480:r=30000/1001" -f lavfi -i "sine=$((300+i*50)):r=48000" -f lavfi -i "sine=$((900+i*50)):r=48000" -map 0 -map 1 -map 2 -t $d -target ntsc-dvd -pix_fmt yuv420p -b:v 900k -maxrate 1500k $n$i.mpg
 x="$x<pgc><vob file=\"$n$i.mpg\" chapters=\"0,$((d/2))\"/></pgc>"; done
echo "$x</titles></titleset></dvdauthor>" > $n.xml; VIDEO_FORMAT=NTSC dvdauthor -o $n -x $n.xml >$n.log 2>&1 || { cat $n.log; exit 1; }; genisoimage -quiet -dvd-video -V "$l" -o $n.iso $n; rm -f $n[0-9].mpg
