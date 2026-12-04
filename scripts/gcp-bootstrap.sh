#!/usr/bin/env bash
# One-time setup for the `deploy-backend` job in .github/workflows/deploy.yml:
# Workload Identity Federation (WIF), so GitHub Actions can deploy to Cloud
# Run without ever holding a long-lived GCP service-account key, plus the
# Artifact Registry repo the backend image gets pushed to. It also
# provisions, per environment, the private GCS buckets (uploads, avatars,
# tutor evidence, corpus, corpus uploads) and the runtime service account Cloud Run deploys
# as, and — optionally — the billing budget that is the only guard on Gemini
# spend once the in-app cap is retired (spec DS3).
#
# Run this ONCE per GCP project (it is safe to re-run — every step is
# idempotent), ideally in Cloud Shell (https://console.cloud.google.com —
# the terminal icon top-right) since gcloud is already installed and
# authenticated there. See docs/ci-cd.md for the credentials this produces
# and where they go.
#
# Prerequisites this script does NOT do for you:
#   - Create the GCP project itself and link a billing account to it
#     (Cloud Run requires one even to stay within the Always Free tier —
#     console.cloud.google.com/billing).
#   - Nothing here costs money by itself; Cloud Run/Artifact Registry only
#     bill for what deploy.yml actually runs (see docs/ci-cd.md's free-tier
#     notes).
#   - The billing budget is optional: set BILLING_ACCOUNT_ID and BUDGET_USD
#     (a plain number of US dollars, e.g. BUDGET_USD=25 — no "USD" suffix)
#     to create it; leave either unset and the script skips it and says so.
set -euo pipefail

: "${PROJECT_ID:?Set PROJECT_ID to your GCP project id, e.g. PROJECT_ID=lemely-prod ./scripts/gcp-bootstrap.sh}"
: "${GITHUB_REPO:=LemelyIG/Lemely}"
: "${BILLING_ACCOUNT_ID:=}"
: "${BUDGET_USD:=}"
REGION="us-central1"
POOL_ID="github"
PROVIDER_ID="github-lemely"
SERVICE_ACCOUNT_ID="lemely-deployer"
AR_REPO="lemely"

echo "== Project: $PROJECT_ID | Repo: $GITHUB_REPO | Region: $REGION =="
gcloud config set project "$PROJECT_ID" --quiet

# Stop before any change if a runtime account can already delete or overwrite verified
# exam files on its corpus bucket. This script only adds roles, so it could never undo
# such a grant itself; the owner removes it. A bucket that cannot be read yet is left to
# the creation step below, which stops on a name it cannot create.
corpus_runtime_sa() {
  echo "lemely-backend-${1}@${PROJECT_ID}.iam.gserviceaccount.com"
}
CORPUS_DELETE_ROLES="roles/storage.objectAdmin roles/storage.objectUser roles/storage.legacyBucketWriter roles/storage.legacyBucketOwner roles/storage.admin"
CORPUS_STRAY_ROLE=""
for CORPUS_ENV in staging production; do
  CORPUS_BUCKET="${PROJECT_ID}-corpus-${CORPUS_ENV}"
  CORPUS_MEMBER="serviceAccount:$(corpus_runtime_sa "$CORPUS_ENV")"
  echo "== Roles on gs://$CORPUS_BUCKET that could delete exam files =="
  if ! gcloud storage buckets describe "gs://$CORPUS_BUCKET" >/dev/null 2>&1; then
    echo "   not readable yet (new project?), nothing to check"
    continue
  fi
  if ! CORPUS_BINDINGS="$(gcloud storage buckets get-iam-policy "gs://$CORPUS_BUCKET" \
    --flatten='bindings[].members' --format='value(bindings.role,bindings.members)')"; then
    echo "ERROR: cannot read the IAM policy of gs://$CORPUS_BUCKET. Nothing was changed." >&2
    exit 1
  fi
  while IFS=$'\t' read -r role member; do
    if [ "$member" = "$CORPUS_MEMBER" ] && [[ " $CORPUS_DELETE_ROLES " == *" $role "* ]]; then
      echo "ERROR: $member holds $role on gs://$CORPUS_BUCKET, which lets it delete or overwrite" >&2
      echo "verified exam files. Remove that binding, then re-run this script:" >&2
      echo "  gcloud storage buckets remove-iam-policy-binding gs://$CORPUS_BUCKET --member=$member --role=$role" >&2
      CORPUS_STRAY_ROLE=1
    fi
  done <<<"$CORPUS_BINDINGS"
done
if [ -n "$CORPUS_STRAY_ROLE" ]; then
  echo "ERROR: nothing was changed." >&2
  exit 1
fi

echo "== Enabling required APIs (safe to re-run) =="
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  iamcredentials.googleapis.com \
  cloudresourcemanager.googleapis.com \
  iam.googleapis.com \
  --quiet

# The same check on the project's own policy: a project grant reaches the corpus bucket
# too, and the bucket's policy does not show it. Predefined roles known to delete objects
# are named; any other role is resolved to its permissions, and one that cannot be read
# stops the script. Only direct grants to the runtime accounts are visible here.
CORPUS_INHERITED_NOTE="Grants through groups, folders or the organization are not checked here; the project owner must check those."
PROJECT_DELETE_ROLES="roles/owner roles/editor roles/storage.admin roles/storage.objectAdmin roles/storage.objectUser roles/storage.legacyBucketWriter roles/storage.legacyBucketOwner"
role_permissions() {
  local scope
  case "$1" in
    projects/*/roles/*)
      scope="${1#projects/}"
      gcloud iam roles describe "${1##*/}" --project="${scope%%/roles/*}" --format='value(includedPermissions)'
      ;;
    organizations/*/roles/*)
      scope="${1#organizations/}"
      gcloud iam roles describe "${1##*/}" --organization="${scope%%/roles/*}" --format='value(includedPermissions)'
      ;;
    *) gcloud iam roles describe "$1" --format='value(includedPermissions)' ;;
  esac
}
echo "== Project roles of the runtime accounts that could delete exam files =="
echo "   $CORPUS_INHERITED_NOTE"
if ! PROJECT_BINDINGS="$(gcloud projects get-iam-policy "$PROJECT_ID" \
  --flatten='bindings[].members' --format='value(bindings.role,bindings.members)')"; then
  echo "ERROR: cannot read the IAM policy of project $PROJECT_ID. Nothing was granted." >&2
  exit 1
fi
PROJECT_STRAY_ROLE=""
while IFS=$'\t' read -r role member; do
  case "$member" in
    "serviceAccount:$(corpus_runtime_sa staging)" | "serviceAccount:$(corpus_runtime_sa production)") ;;
    *) continue ;;
  esac
  why=""
  if [[ " $PROJECT_DELETE_ROLES " == *" $role "* ]]; then
    why="which lets it delete or overwrite verified exam files in the corpus bucket"
  elif ! permissions="$(role_permissions "$role")"; then
    echo "ERROR: cannot read the permissions of $role, which $member holds on project $PROJECT_ID." >&2
    echo "Check that it cannot delete storage objects, then re-run this script." >&2
    PROJECT_STRAY_ROLE=1
    continue
  elif [[ ";$permissions;" == *";storage.objects.delete;"* ]]; then
    why="which includes storage.objects.delete and so lets it delete verified exam files in the corpus bucket"
  fi
  if [ -n "$why" ]; then
    echo "ERROR: $member holds $role on project $PROJECT_ID, $why." >&2
    echo "Remove that binding, then re-run this script:" >&2
    echo "  gcloud projects remove-iam-policy-binding $PROJECT_ID --member=$member --role=$role --all" >&2
    PROJECT_STRAY_ROLE=1
  fi
done <<<"$PROJECT_BINDINGS"
if [ -n "$PROJECT_STRAY_ROLE" ]; then
  echo "ERROR: nothing was granted. $CORPUS_INHERITED_NOTE" >&2
  exit 1
fi

echo "== Artifact Registry repo '$AR_REPO' in $REGION =="
if ! gcloud artifacts repositories describe "$AR_REPO" --location="$REGION" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$AR_REPO" \
    --repository-format=docker \
    --location="$REGION" \
    --description="Lemely backend images (staging + production)"
else
  echo "   already exists, skipping"
fi

echo "== Workload Identity Pool '$POOL_ID' =="
if ! gcloud iam workload-identity-pools describe "$POOL_ID" --location=global >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "$POOL_ID" \
    --location=global \
    --display-name="GitHub Actions"
else
  echo "   already exists, skipping"
fi

POOL_NAME="$(gcloud iam workload-identity-pools describe "$POOL_ID" --location=global --format='value(name)')"

echo "== OIDC Provider '$PROVIDER_ID', locked to $GITHUB_REPO only =="
if ! gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" --location=global --workload-identity-pool="$POOL_ID" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" \
    --location=global \
    --workload-identity-pool="$POOL_ID" \
    --display-name="Lemely repo" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
    --attribute-condition="assertion.repository == '${GITHUB_REPO}'" \
    --issuer-uri="https://token.actions.githubusercontent.com"
else
  echo "   already exists, skipping"
fi

echo "== Deploy service account '$SERVICE_ACCOUNT_ID' =="
SA_EMAIL="${SERVICE_ACCOUNT_ID}@${PROJECT_ID}.iam.gserviceaccount.com"
if ! gcloud iam service-accounts describe "$SA_EMAIL" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$SERVICE_ACCOUNT_ID" \
    --display-name="Lemely GitHub Actions deployer"
else
  echo "   already exists, skipping"
fi

echo "== Granting roles (idempotent — re-adding an existing binding is a no-op) =="
# run.admin: create/update the Cloud Run services. artifactregistry.writer:
# push built images. serviceAccountUser: required to deploy a Cloud Run
# revision that runs as a service account (the project's default compute SA
# unless deploy.yml is changed to specify --service-account).
for ROLE in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="$ROLE" \
    --condition=None \
    --quiet >/dev/null
done

echo "== Enabling storage + budget APIs (safe to re-run) =="
gcloud services enable storage.googleapis.com billingbudgets.googleapis.com --quiet

for ENV in staging production; do
  UPLOADS_BUCKET="${PROJECT_ID}-uploads-${ENV}"
  AVATAR_BUCKET="${PROJECT_ID}-avatars-${ENV}"
  EVIDENCE_BUCKET="${PROJECT_ID}-tutor-evidence-${ENV}"
  RUNTIME_SA_ID="lemely-backend-${ENV}"
  RUNTIME_SA="${RUNTIME_SA_ID}@${PROJECT_ID}.iam.gserviceaccount.com"

  echo "== Runtime service account $RUNTIME_SA_ID =="
  if ! gcloud iam service-accounts describe "$RUNTIME_SA" >/dev/null 2>&1; then
    gcloud iam service-accounts create "$RUNTIME_SA_ID" --display-name="Lemely backend ($ENV)"
  else
    echo "   already exists, skipping"
  fi

  # Scans and mark schemes in one bucket, profile pictures in another, tutors'
  # qualification documents in a third: they have different retention
  # and access shapes, and the 90-day lifecycle below must reach neither
  # avatars nor evidence, which are meant to persist. deploy.yml derives the
  # same three names (tests/test_deploy_evidence_bucket.py checks the
  # evidence one). If creating the evidence bucket fails because the name is
  # taken, another project owns that bucket and the script stops here: do not
  # deploy (docs/deployment.md §5.9 has the way out).
  for BUCKET in "$UPLOADS_BUCKET" "$AVATAR_BUCKET" "$EVIDENCE_BUCKET"; do
    echo "== Bucket gs://$BUCKET (uniform access, no public access) =="
    if ! gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1; then
      gcloud storage buckets create "gs://$BUCKET" --location="$REGION" \
        --uniform-bucket-level-access --public-access-prevention
    else
      echo "   already exists, skipping"
    fi
    # Object access on THIS bucket only — never a project-level storage role.
    # Same idempotency as the deployer roles above: re-adding a binding the
    # account already has is a no-op, not a duplicate.
    gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
      --member="serviceAccount:${RUNTIME_SA}" \
      --role="roles/storage.objectAdmin" \
      --quiet >/dev/null
  done

  # Lifecycle applies to uploads only. The config is a full replace, not an
  # append, so re-running with the same file converges — safe unconditionally.
  echo "== 90-day delete rule on gs://$UPLOADS_BUCKET (uploads only) =="
  gcloud storage buckets update "gs://$UPLOADS_BUCKET" \
    --lifecycle-file="$(dirname "$0")/gcs-lifecycle.json"

  # The evidence bucket only: an existing bucket is brought to the same private
  # state on every run, so one made by hand before this script knew about it
  # cannot stay public. Both settings are idempotent. The backend reads them
  # before its first use of the bucket and refuses it unless both are on
  # (SC-22, lemely/io/storage_gcs.py); reading a bucket's settings needs
  # storage.buckets.get, which objectAdmin does not include, so the runtime
  # account also gets legacyBucketReader on this one bucket (buckets.get plus
  # object listing, which objectAdmin already grants).
  echo "== Enforce uniform access + public access prevention on gs://$EVIDENCE_BUCKET =="
  gcloud storage buckets update "gs://$EVIDENCE_BUCKET" \
    --uniform-bucket-level-access --public-access-prevention
  echo "== legacyBucketReader on gs://$EVIDENCE_BUCKET for $RUNTIME_SA_ID (bucket settings check) =="
  gcloud storage buckets add-iam-policy-binding "gs://$EVIDENCE_BUCKET" \
    --member="serviceAccount:${RUNTIME_SA}" \
    --role="roles/storage.legacyBucketReader" \
    --quiet >/dev/null
  # deploy.yml reads the same settings after each rollout, as the deploy
  # account, and fails the deploy unless the bucket is private and owned by
  # this project. Same read, this one bucket only; the deploy account already
  # deploys revisions that run as the runtime account, so this adds no access
  # it did not effectively have.
  echo "== legacyBucketReader on gs://$EVIDENCE_BUCKET for $SERVICE_ACCOUNT_ID (deploy-time check) =="
  gcloud storage buckets add-iam-policy-binding "gs://$EVIDENCE_BUCKET" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/storage.legacyBucketReader" \
    --quiet >/dev/null

  # Needed for V4 signed URLs. A Cloud Run workload-identity credential has no
  # local signer, so google-cloud-storage signs through the IAM signBlob API —
  # which requires the runtime account to be able to impersonate itself.
  # Without this, avatar URLs fail to sign in production and every profile
  # renders with no picture (`_avatar_url_for` swallows the error by design).
  echo "== serviceAccountTokenCreator on $RUNTIME_SA_ID (self) for signed URLs =="
  gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA" \
    --member="serviceAccount:${RUNTIME_SA}" \
    --role="roles/iam.serviceAccountTokenCreator" \
    --quiet >/dev/null
done

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"

# ---------------------------------------------------------------------------
# Corpus buckets: verified exam files, and the browser uploads they come from.
# Two buckets because a retention policy covers a whole bucket, so one bucket
# could not both keep verified files and drop rejected uploads. deploy.yml
# derives the same names (tests/test_deploy_corpus_bucket.py checks it).
# ---------------------------------------------------------------------------
CORPUS_RETENTION_SECONDS=31557600 # one year as GCS counts it (365.25 days)

# Create the bucket private, or stop before changing one this project does not own.
ensure_owned_private_bucket() {
  local bucket="$1" owner
  echo "== Bucket gs://$bucket (uniform access, no public access) =="
  if ! gcloud storage buckets describe "gs://$bucket" >/dev/null 2>&1; then
    if ! gcloud storage buckets create "gs://$bucket" --location="$REGION" \
      --uniform-bucket-level-access --public-access-prevention; then
      echo "ERROR: cannot read or create gs://$bucket. Bucket names are global: another project" >&2
      echo "may own this name. Do not deploy; see docs/deployment.md section 5.10." >&2
      exit 1
    fi
  else
    echo "   already exists, skipping"
  fi
  owner="$(gcloud storage buckets describe "gs://$bucket" --raw --format='value(projectNumber)')"
  if [ -z "$PROJECT_NUMBER" ] || [ "$owner" != "$PROJECT_NUMBER" ]; then
    echo "ERROR: gs://$bucket belongs to project number '${owner:-unknown}', not this project's" >&2
    echo "'$PROJECT_NUMBER'. Nothing on it was changed. Do not deploy; see docs/deployment.md section 5.10." >&2
    exit 1
  fi
  gcloud storage buckets update "gs://$bucket" \
    --uniform-bucket-level-access --public-access-prevention
}

# Set one year of retention if the bucket has less. Never shortens, removes or
# locks a policy. A failed read stops the script (set -e): it is not "no policy".
ensure_corpus_retention() {
  local bucket="$1" period locked
  echo "== One-year retention on gs://$bucket (unlocked) =="
  period="$(gcloud storage buckets describe "gs://$bucket" --raw --format='value(retentionPolicy.retentionPeriod)')"
  locked="$(gcloud storage buckets describe "gs://$bucket" --raw --format='value(retentionPolicy.isLocked)')"
  if ! [[ "${period:-0}" =~ ^[0-9]+$ ]]; then
    echo "ERROR: cannot read the retention period of gs://$bucket (got '$period')." >&2
    exit 1
  fi
  if [ "${period:-0}" -ge "$CORPUS_RETENTION_SECONDS" ]; then
    echo "   already ${period}s, leaving it alone"
  elif [ -n "$locked" ] && [ "$(printf '%s' "$locked" | tr '[:upper:]' '[:lower:]')" != "false" ]; then
    echo "ERROR: gs://$bucket has a locked retention policy of ${period}s. Extending a locked policy" >&2
    echo "cannot be undone, so this script does not do it." >&2
    exit 1
  else
    gcloud storage buckets update "gs://$bucket" --retention-period="${CORPUS_RETENTION_SECONDS}s"
  fi
}

# Uploads are deleted by discard and by a two-day lifecycle rule; a retention policy
# would block both, so an uploads bucket must have none. This script never shortens a
# policy, so it stops and names the fix.
ensure_no_uploads_retention() {
  local bucket="$1" period locked
  period="$(gcloud storage buckets describe "gs://$bucket" --raw --format='value(retentionPolicy.retentionPeriod)')"
  locked="$(gcloud storage buckets describe "gs://$bucket" --raw --format='value(retentionPolicy.isLocked)')"
  if ! [[ "${period:-0}" =~ ^[0-9]+$ ]]; then
    echo "ERROR: cannot read the retention period of gs://$bucket (got '$period')." >&2
    exit 1
  fi
  if [ "${period:-0}" -eq 0 ]; then
    return
  fi
  echo "ERROR: gs://$bucket has a retention policy of ${period}s. Unverified uploads must be" >&2
  echo "deleted after two days and on discard, which retention blocks." >&2
  if [ -n "$locked" ] && [ "$(printf '%s' "$locked" | tr '[:upper:]' '[:lower:]')" != "false" ]; then
    echo "The policy is locked and cannot be removed: use another uploads bucket." >&2
  else
    echo "If this bucket holds nothing that needs it, remove the policy, then re-run this script:" >&2
    echo "  gcloud storage buckets update gs://$bucket --clear-retention-period" >&2
  fi
  exit 1
}

grant_on_bucket() {
  echo "== $3 on gs://$1 for ${2%%@*} =="
  gcloud storage buckets add-iam-policy-binding "gs://$1" \
    --member="serviceAccount:$2" --role="$3" --quiet >/dev/null
}

for CORPUS_ENV in staging production; do
  CORPUS_BUCKET="${PROJECT_ID}-corpus-${CORPUS_ENV}"
  CORPUS_UPLOADS_BUCKET="${PROJECT_ID}-corpus-uploads-${CORPUS_ENV}"
  CORPUS_RUNTIME_SA="$(corpus_runtime_sa "$CORPUS_ENV")"

  # Verified files. Retention comes before any grant. The runtime account can
  # create and read but holds no storage.objects.delete here, so it can neither
  # delete nor overwrite. No lifecycle rule, no CORS.
  ensure_owned_private_bucket "$CORPUS_BUCKET"
  ensure_corpus_retention "$CORPUS_BUCKET"
  gcloud storage buckets update "gs://$CORPUS_BUCKET" --clear-lifecycle --clear-cors
  # legacyBucketReader is the bucket settings check (storage.buckets.get), for
  # the backend at first use and for deploy.yml after each rollout.
  grant_on_bucket "$CORPUS_BUCKET" "$CORPUS_RUNTIME_SA" roles/storage.objectCreator
  grant_on_bucket "$CORPUS_BUCKET" "$CORPUS_RUNTIME_SA" roles/storage.objectViewer
  grant_on_bucket "$CORPUS_BUCKET" "$CORPUS_RUNTIME_SA" roles/storage.legacyBucketReader
  grant_on_bucket "$CORPUS_BUCKET" "$SA_EMAIL" roles/storage.legacyBucketReader

  # Unverified uploads: deleted after two days.
  ensure_owned_private_bucket "$CORPUS_UPLOADS_BUCKET"
  ensure_no_uploads_retention "$CORPUS_UPLOADS_BUCKET"
  gcloud storage buckets update "gs://$CORPUS_UPLOADS_BUCKET" \
    --lifecycle-file="$(dirname "$0")/gcs-corpus-uploads-lifecycle.json"
  # Browsers upload in staging only; production never accepts one.
  if [ "$CORPUS_ENV" = staging ]; then
    gcloud storage buckets update "gs://$CORPUS_UPLOADS_BUCKET" \
      --cors-file="$(dirname "$0")/gcs-corpus-uploads-cors.json"
  else
    gcloud storage buckets update "gs://$CORPUS_UPLOADS_BUCKET" --clear-cors
  fi
  grant_on_bucket "$CORPUS_UPLOADS_BUCKET" "$CORPUS_RUNTIME_SA" roles/storage.objectAdmin
  grant_on_bucket "$CORPUS_UPLOADS_BUCKET" "$CORPUS_RUNTIME_SA" roles/storage.legacyBucketReader
  grant_on_bucket "$CORPUS_UPLOADS_BUCKET" "$SA_EMAIL" roles/storage.legacyBucketReader
done

echo "== Billing budget (the only spend guard once the in-app cap is retired, DS3) =="
BUDGET_NAME="lemely-${PROJECT_ID}"
if [ -n "${BILLING_ACCOUNT_ID:-}" ] && [ -n "${BUDGET_USD:-}" ]; then
  if ! gcloud billing budgets list --billing-account="$BILLING_ACCOUNT_ID" --format='value(displayName)' | grep -qx "$BUDGET_NAME"; then
    gcloud billing budgets create --billing-account="$BILLING_ACCOUNT_ID" \
      --display-name="$BUDGET_NAME" \
      --budget-amount="${BUDGET_USD}USD" \
      --filter-projects="projects/${PROJECT_ID}" \
      --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0
    BUDGET_SUMMARY="created ('$BUDGET_NAME', \$${BUDGET_USD}, alerts at 50/90/100%)"
  else
    echo "   already exists, skipping"
    BUDGET_SUMMARY="already existed ('$BUDGET_NAME') — left as-is"
  fi
else
  echo "   SKIPPED: set BILLING_ACCOUNT_ID and BUDGET_USD to create the budget."
  echo "   Without it nothing stops Gemini spend — the web app enforces no cap (spec DS3)."
  BUDGET_SUMMARY="NOT CREATED — set BILLING_ACCOUNT_ID and BUDGET_USD and re-run this script"
fi

echo "== Binding WIF: only workflows running as $GITHUB_REPO may impersonate $SA_EMAIL =="
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/${POOL_NAME}/attribute.repository/${GITHUB_REPO}" \
  --quiet >/dev/null

PROVIDER_NAME="$(gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" --location=global --workload-identity-pool="$POOL_ID" --format='value(name)')"

cat <<EOF

== Done. Add these as GitHub repository VARIABLES (not secrets — none of ==
== this is sensitive; WIF has no key to leak) — Settings > Secrets and    ==
== variables > Actions > Variables tab:                                  ==

  GCP_PROJECT_ID                 = ${PROJECT_ID}
  GCP_WORKLOAD_IDENTITY_PROVIDER  = ${PROVIDER_NAME}
  GCP_SERVICE_ACCOUNT             = ${SA_EMAIL}

Upload buckets and runtime identities (no new GitHub variable needed —
deploy.yml derives both from GCP_PROJECT_ID above):

  gs://${PROJECT_ID}-uploads-staging      lemely-backend-staging@${PROJECT_ID}.iam.gserviceaccount.com
  gs://${PROJECT_ID}-uploads-production   lemely-backend-production@${PROJECT_ID}.iam.gserviceaccount.com

Tutor evidence buckets (private; deploy.yml sets LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET
to these names, no new GitHub variable needed):

  gs://${PROJECT_ID}-tutor-evidence-staging
  gs://${PROJECT_ID}-tutor-evidence-production

Corpus buckets (private; deploy.yml sets LEMELY_STORAGE__CORPUS_BUCKET and
LEMELY_STORAGE__CORPUS_UPLOADS_BUCKET to these names):

  gs://${PROJECT_ID}-corpus-staging      gs://${PROJECT_ID}-corpus-uploads-staging
  gs://${PROJECT_ID}-corpus-production   gs://${PROJECT_ID}-corpus-uploads-production

The backend uses an evidence or corpus bucket only if it is owned by project number
${PROJECT_NUMBER}. deploy.yml reads that number from
GCP_WORKLOAD_IDENTITY_PROVIDER, so confirm the value you set there starts with
projects/${PROJECT_NUMBER}/ (no new variable is needed).

Billing budget: ${BUDGET_SUMMARY}

It can take a few minutes for IAM/WIF changes to propagate — if the first
deploy run 403s on the auth step, re-run it once things settle.
EOF
