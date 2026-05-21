#!/bin/bash
cd /home/ubuntu/moonshot-cex
source .venv/bin/activate
export PYTHONPATH=.
python scripts/reconcile_income.py >> logs/reconcile.log 2>&1
