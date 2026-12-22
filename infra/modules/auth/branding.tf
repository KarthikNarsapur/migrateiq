# Style of the managed login pages (sign-in, sign-up, code entry, MFA) for the
# web client, in the colours of the landing page (frontend/src/landing/tokens.css).
# Light and dark follow the browser.
#
# login_branding.json is a partial document: the API keeps its defaults for
# settings that are not sent (CreateManagedLoginBranding, AWS SDK for Go v2 API
# comments). Every key in it is in the document that the provider's own
# acceptance tests apply (internal/service/cognitoidp/managed_login_branding_test.go,
# v6.75.0). The value "DYNAMIC" (follow the browser) is the exception: the tests
# apply only LIGHT and DARK, so a live apply has to prove it. Do not add a key from memory: Cognito can reject an unknown one.
# tests/test_infra_login_branding_static.py holds the list of keys and checks
# the contrast. Colours are RRGGBBAA in lower case, without "#".
#
# Keeping plans clean:
# - jsonencode(jsondecode(...)) gives the compact, sorted form the provider
#   stores. Raw file text shows a change on every plan
#   (hashicorp/terraform-provider-aws issue 49785).
# - No numbers in the document: Cognito returns 8 as 8.0, which the provider
#   sees as a change (same issue). The default corner radius is already 8.
# - To drop a key, set it to the Cognito default instead of deleting it. An
#   update keeps settings that are not sent, so a deleted key would come back.
#
# No logo or other asset: no official file has been supplied, and any change to
# an asset block replaces the style, which takes the pages down while it runs.
resource "aws_cognito_managed_login_branding" "web" {
  count = var.domain_prefix == "" ? 0 : 1

  user_pool_id = aws_cognito_user_pool.this.id
  client_id    = aws_cognito_user_pool_client.web.id
  settings     = jsonencode(jsondecode(file("${path.module}/login_branding.json")))
}
