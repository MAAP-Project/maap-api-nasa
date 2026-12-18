import os

def str2bool(v):
  return v.lower() in ("y", "yes", "true", "t", "1")


MAAP_API_URL = os.getenv('MAAP_API_URL', "http://localhost:5000/api")
API_HOST_URL = os.getenv('API_HOST_URL', 'http://0.0.0.0:5000/')

# Flask settings
FLASK_SERVER_NAME = os.getenv('FLASK_SERVER_NAME', 'localhost:5000')
FLASK_DEBUG = str2bool(os.getenv('FLASK_DEBUG', 'True'))  # Do not use debug mode in production

# Flask-Restplus settings
RESTPLUS_SWAGGER_UI_DOC_EXPANSION = os.getenv('RESTPLUS_SWAGGER_UI_DOC_EXPANSION', 'list')
RESTPLUS_VALIDATE = str2bool(os.getenv('RESTPLUS_VALIDATE', 'True'))
RESTPLUS_MASK_SWAGGER = str2bool(os.getenv('RESTPLUS_MASK_SWAGGER', 'False'))
RESTPLUS_ERROR_404_HELP = str2bool(os.getenv('RESTPLUS_ERROR_404_HELP', 'False'))

CMR_TOKEN_SERVICE_URL = os.getenv('CMR_TOKEN_SERVICE_URL', 'https://cmr.earthdata.nasa.gov/legacy-services/rest/tokens')

# MAAP DEV
CMR_URL = os.getenv('CMR_URL', 'https://cmr.maap-project.org')
CMR_API_TOKEN = os.getenv('CMR_API_TOKEN', '')
CMR_CLIENT_ID = os.getenv('CMR_CLIENT_ID','')
###
# Inherited from sister, currently not used on MAAP
# TODO: Remove references in code
CMR_PROVIDER = os.getenv('CMR_PROVIDER', 'MAAP')
UMM_C_VERSION = os.getenv('UMM_C_VERSION', '1.9')
UMM_G_VERSION = os.getenv('UMM_G_VERSION', '1.6')
# END Sister inherited section
###
MAAP_WMTS_XML = os.getenv('MAAP_WMTS_XML', '/maap-api-nasa/api/maap.wmts.xml')
MAAP_EDL_CREDS = os.getenv('MAAP_EDL_CREDS','')
MAAP_TEMP_URS_TOKEN = os.getenv('MAAP_TEMP_URS_TOKEN','')
# EarthData Login OAuth token endpoint, used to refresh stored user EDL tokens directly. 
EDL_TOKEN_URL = os.getenv('EDL_TOKEN_URL', 'https://urs.earthdata.nasa.gov/oauth/token')

# GIT settings
GIT_REPO_URL = os.getenv('GIT_REPO_URL','https://gitlab-ci-token:$TOKEN@repo.dit.maap-project.org/root/register-job.git')
GIT_API_URL = os.getenv('GIT_API_URL', 'https://repo.dit.maap-project.org/api/v4/projects')
REGISTER_JOB_REPO_ID = os.getenv('REGISTER_JOB_REPO_ID', '')  # Enter project ID for register job repo

# GTILAB Settings
GITLAB_URL = os.getenv('GITLAB_URL', 'https://repo.dit.maap-project.org')
GITLAB_TOKEN = os.getenv('GITLAB_TOKEN', 'foobar')
GITLAB_API_TOKEN = os.getenv('GITLAB_API_TOKEN','')  # New setting inherited from sister, remove comment after API is stable
# Credentials injected into algorithm repository URLs that point at the MAAP GitLab host, so the
# downstream HySDS container build can clone them once anonymous repo access is disabled.
# GITLAB_CLONE_USER is the GitLab service account that owns the read_repository PAT.
# GITLAB_CLONE_TOKEN_VAR names the environment variable that holds that PAT on the build system;
# the API only writes the literal placeholder "${<var>}" into config.txt, never the token itself.
GITLAB_CLONE_USER = os.getenv('GITLAB_CLONE_USER', 'maap-api-svc')
GITLAB_CLONE_TOKEN_VAR = os.getenv('GITLAB_CLONE_TOKEN_VAR', 'GITLAB_CLONE_TOKEN')
DEPLOY_PROCESS_EXECUTION_VENUE = os.getenv('DEPLOY_PROCESS_EXECUTION_VENUE', 'gitlab')
GITLAB_PROJECT_ID_POST_PROCESS = os.getenv('GITLAB_PROJECT_ID_POST_PROCESS', 31)
GITLAB_BUILD_APP_PACK_PROJECT_ID = os.getenv('GITLAB_BUILD_APP_PACK_PROJECT_ID')
GITLAB_BUILD_APP_PACK_PIPELINE_REF = os.getenv('GITLAB_BUILD_APP_PACK_PIPELINE_REF', 'main')
GITLAB_BUILD_APP_PACK_PIPELINE_TOKEN = os.getenv('GITLAB_BUILD_APP_PACK_PIPELINE_TOKEN')
GITLAB_POST_PROCESS_PIPELINE_REF = os.getenv('GITLAB_POST_PROCESS_PIPELINE_REF', 'main')
GITLAB_OGC_APP_PACK_PROJECT_ID = os.getenv('GITLAB_OGC_APP_PACK_PROJECT_ID')
REPO_NAME = os.getenv('REPO_NAME', 'register-job')
REPO_PATH = os.getenv('REPO_PATH', '/home/ubuntu/repo')
VERSION = os.getenv('VERSION', 'main')
SUPPORTED_EXTENSIONS = os.getenv('SUPPORTED_EXTENSIONS', 'py,java,sh').split(',')
THIRD_PARTY_SECRET_TOKEN_GITLAB = os.getenv('THIRD_PARTY_SECRET_TOKEN_GITLAB', '')

# Docker container URL
CONTAINER_URL = os.getenv('CONTAINER_URL', 'registry.dit.maap-project.org/root/dps_plot:master')

# HySDS Settings
HYSDS_VERSION = os.getenv('HYSDS_VERSION', "v4.0")
MOZART_URL = os.getenv('MOZART_URL', 'https://[MOZART_IP]/mozart/api/v0.2')
MOZART_V1_URL = os.getenv('MOZART_V1_URL', 'https://[MOZART_IP]/mozart/api/v0.1')  # new from sister
GRQ_URL = os.getenv('GRQ_URL', 'http://[GRQ_IP]:8878/api/v0.1')  # new from sister
LW_QUEUE = os.getenv('LW_QUEUE', 'system-jobs-queue')
HYSDS_LW_VERSION = os.getenv('HYSDS_LW_VERSION', 'v1.2.2')
GRQ_REST_URL = os.getenv('GRQ_REST_URL', 'http://[GRQ_IP]/api/v0.1')
S3_CODE_BUCKET = os.getenv('S3_CODE_BUCKET', 's3://[S3_BUCKET_NAME]')
DPS_MACHINE_TOKEN = os.getenv('DPS_MACHINE_TOKEN', '')
PROJECT_QUEUE_PREFIX = os.getenv('PROJECT_QUEUE_PREFIX', "maap")

# FASTBROWSE API
TILER_ENDPOINT = os.getenv('TILER_ENDPOINT', 'https://d852m4cmf5.execute-api.us-east-1.amazonaws.com')

# 3D Tiles API
DATA_SYSTEM_SERVICES_API_BASE = os.getenv('DATA_SYSTEM_SERVICES_API_BASE', 'https://llxbmdibvf.execute-api.us-east-1.amazonaws.com/test')
DATA_SYSTEM_FILES_PATH = os.getenv('DATA_SYSTEM_FILES_PATH', '/file-staging/nasa-map/')

# CAS
CAS_SECRET_KEY = os.getenv('CAS_SECRET_KEY', '')
CAS_SERVER_NAME = os.getenv('CAS_SERVER_NAME', 'https://auth.dit.maap-project.org/cas')
CAS_AFTER_LOGIN = os.getenv('CAS_AFTER_LOGIN', 'api.members_self')
CAS_PROXY_DECRYPTION_TOKEN = os.getenv('CAS_PROXY_DECRYPTION_TOKEN', '')

# Query Service
QS_STATE_MACHINE_ARN = os.getenv('QS_STATE_MACHINE_ARN', 'arn:aws:states:us-east-1:532321095167:stateMachine:maap-api-query-service-dev-RunQuery')
QS_RESULT_BUCKET = os.getenv('QS_RESULT_BUCKET', 'maap-api-query-service-dev-query-results')

# AWS
AWS_REGION = os.getenv('AWS_REGION', 'us-east-1')
WORKSPACE_BUCKET = os.getenv('WORKSPACE_BUCKET', '')
WORKSPACE_BUCKET_ARN = os.getenv('WORKSPACE_BUCKET_ARN', '')
WORKSPACE_MOUNT_PRIVATE = os.getenv('WORKSPACE_MOUNT_PRIVATE', 'my-private-bucket')
WORKSPACE_MOUNT_PUBLIC = os.getenv('WORKSPACE_MOUNT_PUBLIC', 'my-public-bucket')
WORKSPACE_MOUNT_SHARED = os.getenv('WORKSPACE_MOUNT_SHARED', 'shared-buckets')
WORKSPACE_MOUNT_TRIAGE = os.getenv('WORKSPACE_MOUNT_TRIAGE', 'triaged-jobs')
WORKSPACE_MOUNT_SUCCESSFUL_JOBS = os.getenv('WORKSPACE_MOUNT_SUCCESSFUL_JOBS', 'dps_output')
# Workspace mount that holds org buckets as <mount>/<bucket>/<prefix>/... (job outputs in org buckets)
WORKSPACE_MOUNT_ORG_BUCKETS = os.getenv('WORKSPACE_MOUNT_ORG_BUCKETS', 'my-team-buckets')
AWS_SHARED_WORKSPACE_BUCKET_PATH = os.getenv('AWS_SHARED_WORKSPACE_BUCKET_PATH', 'shared')
AWS_TRIAGE_WORKSPACE_BUCKET_PATH = os.getenv('AWS_TRIAGE_WORKSPACE_BUCKET_PATH', 'dataset/triaged_job')
AWS_REQUESTER_PAYS_BUCKET_ARN = os.getenv('AWS_REQUESTER_PAYS_BUCKET_ARN', 'arn:aws:iam::???:role/???')

# DB
DATABASE_URL = os.getenv('DATABASE_URL', 'postgresql://maapuser:mysecretpassword@host.docker.internal/maap')
FERNET_KEY = os.getenv('FERNET_KEY','')

# File Upload Security
MAX_SSH_KEY_SIZE_BYTES = int(os.getenv('MAX_SSH_KEY_SIZE_BYTES', 4 * 1024)) # 4KB
ALLOWED_SSH_KEY_EXTENSIONS = os.getenv('ALLOWED_SSH_KEY_EXTENSIONS', '.txt,.pub,.key,').split(',') # Empty string for no extension
MAX_SHAPEFILE_ZIP_SIZE_BYTES = int(os.getenv('MAX_SHAPEFILE_ZIP_SIZE_BYTES', 10 * 1024 * 1024)) # 10MB
MAX_SHAPEFILE_UNCOMPRESSED_SIZE_BYTES = int(os.getenv('MAX_SHAPEFILE_UNCOMPRESSED_SIZE_BYTES', 50 * 1024 * 1024)) # 50MB
REQUESTS_TIMEOUT_SECONDS = int(os.getenv('REQUESTS_TIMEOUT_SECONDS', 10))
# CMR searches: connect timeout is short, read timeout is generous because a
# full 2000-result echo10 page can take several seconds. Transient 502/503/504
# responses and connection errors are retried this many times with backoff.
CMR_CONNECT_TIMEOUT_SECONDS = int(os.getenv('CMR_CONNECT_TIMEOUT_SECONDS', 5))
CMR_READ_TIMEOUT_SECONDS = int(os.getenv('CMR_READ_TIMEOUT_SECONDS', 60))
CMR_RETRIES = int(os.getenv('CMR_RETRIES', 3))


# SMTP
SMTP_HOSTNAME = os.getenv('SMTP_HOSTNAME', 'my_smtp_hostname')
SMTP_PORT = int(os.getenv('SMTP_PORT', '9999'))
SMTP_USERNAME = os.getenv('SMTP_USERNAME', 'my_smtp_username')
SMTP_PASSWORD = os.getenv('SMTP_PASSWORD', 'my_smtp_password')
SMTP_DEBUG_LEVEL = int(os.getenv('SMTP_DEBUG_LEVEL', 1))

# EMAIL ADDRESSES
EMAIL_NO_REPLY = os.getenv('EMAIL_NO_REPLY', "")
EMAIL_SUPPORT = os.getenv('EMAIL_SUPPORT', "")
EMAIL_ADMIN = os.getenv('EMAIL_ADMIN', "")
EMAIL_JPL_ADMINS = os.getenv('EMAIL_JPL_ADMINS', "")  # Use a comma to delimit emails, if more than one

# Member email notifications (registration/activation/deactivation) are
# disabled by default: the Hub environment is the control center for all user
# communication, and the API email templates are out of date. Flip to True to
# re-enable once the templates are refreshed.
MEMBER_EMAIL_NOTIFICATIONS_ENABLED = str2bool(os.getenv('MEMBER_EMAIL_NOTIFICATIONS_ENABLED', 'False'))

# PORTAL PATHS
PORTAL_ADMIN_DASHBOARD_PATH = os.getenv('PORTAL_ADMIN_DASHBOARD_PATH', '')

# WELCOME EMAIL (admin-triggered from the Console: Admin > Users > "Send welcome email")
# Blank MAAP_HUB_URL derives the Hub URL from the environment (https://hub[.<env>].maap-project.org).
MAAP_HUB_URL = os.getenv('MAAP_HUB_URL', '')
MAAP_DOCS_URL = os.getenv('MAAP_DOCS_URL', 'https://docs.maap-project.org/en/hub/')
MAAP_SLACK_INVITE_URL = os.getenv('MAAP_SLACK_INVITE_URL',
                                  'https://join.slack.com/t/esa-nasa-maap/shared_invite/zt-49i483gwk-tVgMd3Dg8FvaMFxDitP02g')
MAAP_MAILING_LIST_EMAIL = os.getenv('MAAP_MAILING_LIST_EMAIL', 'nasa-maap-users-join@lists.nasa.gov')
MAAP_WELCOME_EMAIL_CC = os.getenv('MAAP_WELCOME_EMAIL_CC', 'support@maap-project.org')  # comma-delimited
MAAP_SUPPORT_CONTACT_EMAIL = os.getenv('MAAP_SUPPORT_CONTACT_EMAIL', 'support@maap-project.org')  # named in the body

# ESA Interoperability
ESA_ISS_HOST = os.getenv('ESA_ISS_HOST', "")
ESA_EDL_SYS_ACCOUNT = os.getenv('ESA_EDL_SYS_ACCOUNT', "")

# ESA Gateway - Joint Token Exchange
ESA_GATEWAY_BASE_URL = os.getenv('ESA_GATEWAY_BASE_URL', "")
ESA_ADMIN_API_KEY = os.getenv('ESA_ADMIN_API_KEY', "")
NASA_ADMIN_API_KEY = os.getenv('NASA_ADMIN_API_KEY', "")
NASA_CAS_OIDC_ORIGIN = os.getenv('NASA_CAS_OIDC_ORIGIN', "https://auth.maap-project.org/cas/oidc")
# OIDC origin identifying the ESA platform. 
ESA_OIDC_ORIGIN = os.getenv('ESA_OIDC_ORIGIN', "http://eoiam-idp.eo.esa.int")
TOKEN_DEFAULT_EXPIRY_SECONDS = int(os.getenv('TOKEN_DEFAULT_EXPIRY_SECONDS', '86400'))

# System-issued DPS job token: a single personal access token per user, handed
# to DPS jobs by the members endpoint (dps-token requests) and reused across
# jobs. A new one is issued once the current token has less than
# DPS_TOKEN_RENEWAL_THRESHOLD_SECONDS of life left, so any job that starts
# always receives a token valid for at least that long (the previous token is
# left to expire naturally so running jobs are not cut off).
DPS_TOKEN_EXPIRY_SECONDS = int(os.getenv('DPS_TOKEN_EXPIRY_SECONDS', str(48 * 3600)))
DPS_TOKEN_RENEWAL_THRESHOLD_SECONDS = int(os.getenv('DPS_TOKEN_RENEWAL_THRESHOLD_SECONDS', str(24 * 3600)))

# Keycloak Configuration
KEYCLOAK_SERVER_URL = os.getenv('KEYCLOAK_SERVER_URL', "")
KEYCLOAK_REALM = os.getenv('KEYCLOAK_REALM', "")
KEYCLOAK_CLIENT_ID = os.getenv('KEYCLOAK_CLIENT_ID', "")
KEYCLOAK_CLIENT_SECRET = os.getenv('KEYCLOAK_CLIENT_SECRET', "") 
# JWKS endpoint for public keys
KEYCLOAK_JWKS_URL = f"{KEYCLOAK_SERVER_URL}realms/{KEYCLOAK_REALM}/protocol/openid-connect/certs"
# Expected audience (must match Keycloak client ID)
JWT_AUDIENCE = KEYCLOAK_CLIENT_ID

CLIENT_SETTINGS = {
    "maap_endpoint": {
        "search_granule_url": "cmr/granules",
        "search_collection_url": "cmr/collections",
        "algorithm_register": "mas/algorithm",
        "algorithm_build": "dps/algorithm/build",
        "mas_algo": "mas/algorithm",
        "dps_job": "dps/job",
        "processes_ogc": "ogc/processes",
        "deployment_jobs_ogc": "ogc/deploymentJobs",
        "jobs_ogc": "ogc/jobs",
        "wmts": "wmts",
        "member": "members/self",
        "member_dps_token": "members/dps/userImpersonationToken",
        "requester_pays": "members/self/awsAccess/requesterPaysBucket",
        "edc_credentials": "members/self/awsAccess/edcCredentials/{endpoint_uri}",
        "s3_signed_url": "members/self/presignedUrlS3/{bucket}/{key}",
        "workspace_bucket_credentials": "members/self/awsAccess/workspaceBucket"
    },
    "service": {
        "maap_token": "some-token",
        "tiler_endpoint": "https://8e9mu91qr6.execute-api.us-east-1.amazonaws.com/production",
    },
    "search": {
        "indexed_attributes" : [
            "site_name,Site Name,string",
            "data_format,Data Format,string",
            "track_number,Track Number,float",
            "polarization,Polarization,string",
            "dataset_status,Dataset Status,string",
            "geolocated,Geolocated,boolean",
            "spat_res,Spatial Resolution,float",
            "samp_freq,Sampling Frequency,float",
            "acq_mode,Acquisition Mode,string",
            "band_ctr_freq,Band Center Frequency,float",
            "freq_band_name,Frequency Band Name,string",
            "swath_width,Swath Width,float",
            "field_view,Field of View,float",
            "laser_foot_diam,Laser Footprint Diameter,float",
            "pass_number,Pass Number,int",
            "revisit_time,Revisit Time,float",
            "flt_number,Flight Number,int",
            "number_plots,Number of Plots,int",
            "plot_area,Plot Area,float",
            "subplot_size,Subplot Size,float",
            "tree_ht_meas_status,Tree Height Measurement Status,boolean",
            "br_ht_meas_status,Breast Height Measurement Status,boolean",
            "br_ht,Breast Height,float",
            "beam,Beam,int",
            "intensity_status,intensity Status,boolean",
            "ret_dens,Return Density,float",
            "ret_per_pulse,Returns Per Pulse,string",
            "min_diam_meas,Minimum Diameter Measured,float",
            "allometric_model_appl,Allometric Model Applied,string",
            "stem_mapped_status,Stem Mapped Status,boolean",
            "br_ht_modeled_status,Breast Height Modeled Status,boolean",
            "flt_alt,Flight Altitude,float",
            "gnd_elev,Ground Elevation,float",
            "hdg,Heading,float",
            "swath_slant_rg_st_ang,Swath Slant Range Start Angle,float",
            "azm_rg_px_spacing,Azimuth Range Pixel Spacing,float",
            "slant_rg_px_spacing,Slant Range Pixel Spacing,float",
            "acq_type,Acquisition Type,string",
            "orbit_dir,Orbit Direction,string",
            "modis_pft,MODIS PFT,string",
            "wwf_ecorgn,WWF Ecoregion,string",
            "band_ctr_wavelength,Band Center Wavelength,float",
            "swath_slant_rg_end_ang,Swath Slant Range End Angle,float"
        ]
    }
}
