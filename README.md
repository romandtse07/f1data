# F1 Data Stack
Tentative plan.  Some of this is windows specific, like bootstrap and gcloud folder location
- set up python environment, check out fastf1 for kind of complete with circuit, openf1 for history
  - fastf1 needs a key, just go with openf1.
- test pulls.  
  - using a free tier warehouse anyway but just checking
  - is drs status the battery button now or still the flaps?
- meetings has a lot of information, check circuit info url referencing geometry:  needs to be dumped outside this as dim

## API Source Wrappers
From initial exploration of source, independent of Airflow

## Terraform
Manage cloud resources for this project, manually bootstrapped a bucket location for the state going forward

## Airflow (Astro)
Pipelines to run jobs in the future