#!/bin/bash

docker buildx build --pull --no-cache --platform linux/amd64 -f ./Dockerfile -t supremelobsterdocker/solar-power-plotter:latest . --push
