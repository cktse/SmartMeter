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

# scripts the Home Assistant host runs to refresh the data files (docs/spec-ota-config.md, section 10)
HA_SCRIPTS = utils/refresh.sh \
        utils/samedata.py \
        utils/tepco_scraper.py \
        utils/tokyo_adj_scraper.py \
        utils/tepco_kenshinbi.py

# how files are copied to the Home Assistant host; use "scp -O" if its ssh server has no sftp
SCP ?= scp

# settings for this machine (SCP, HA, ...), in a file that is not committed
-include local.mk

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

# copy the history cache's month files from the device into ./hist (stops the app, like push)
pull:
	mpremote cp -r :hist .

# copy the refresh scripts to the Home Assistant host, e.g. make deploy-ha HA=user@homeassistant.local:config/smartmeter
deploy-ha:
	@test -n "$(HA)" || { echo "usage: make deploy-ha HA=user@host:config/smartmeter"; exit 2; }
	@git ls-files --error-unmatch $(HA_SCRIPTS) > /dev/null
	@git diff --quiet HEAD -- $(HA_SCRIPTS) || { echo "ERROR: pending git commit"; exit 1; }
	@tmp=$$(mktemp -d) && git log -1 --format='Deployed from SmartMeter %H (%cs)' > $$tmp/VERSION \
		&& $(SCP) $(HA_SCRIPTS) $$tmp/VERSION $(HA); rc=$$?; rm -rf $$tmp; exit $$rc

