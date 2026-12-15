#!/bin/bash

docker buildx build --platform linux/arm/v7 -f ./Dockerfile -t supremelobsterdocker/solar-power-plotter:1.0.0 . --push
