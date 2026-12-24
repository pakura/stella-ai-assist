#!/bin/sh
set -eu
launchctl bootout "gui/$(id -u)/ge.stella.voice"
echo 'სტელა გაჩერებულია მომდევნო შესვლამდე ან ხელახლა გაშვებამდე.'
