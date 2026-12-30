ID = $(shell basename $$(pwd))

FILES = BP35A1.py \
        history.py \
        configsync.py \
        charge.py \
        chargedb.py	\
    	mqtt.py \
        ntptime.py \
        logging.py

APPS =  apps/SMM.py

MAIN =  main.py

CFGS =  calendar.json \
        nencho_saiene.json\
        SmartMeter.json \
        tepco_b.json

all: $(CFGS) $(MAIN)

# main.py is the script which runs automatically after reboot
$(MAIN): $(APPS)
	cp $< $@

# refresh json config in utils
refresh:
	cd ./utils && ./refresh.sh

# push json config from utils into staging
%.json: utils/%.json
	cp $< $@

# push into device from staging
push:
	mpremote cp $(CFGS) :
	mpremote cp $(FILES) :
	mpremote cp $(APPS) :apps
	mpremote cp $(MAIN) :

# copy the history cache's month files from the device into ./hist (stops the app, like push)
pull:
	mpremote cp -r :hist .

# run against local apps/SMM.py
run:
	mpremote run apps/SMM.py

connect:
	@echo "Use ^C to break from bootup to get into Python prompt, then ^] to exit mpremote"
	mpremote connect /dev/tty.usbserial-5B1E0460401

# run the automated tests on the development machine (no device needed)
test:
	python3 -B tests/run.py

# regenerate the test baselines; review the diff before committing
baseline:
	python3 -B tests/run.py --update
