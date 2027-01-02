# REST API behind a Cognito ID-token authorizer.
#
# ID tokens only (rule 1): the authorizer is COGNITO_USER_POOLS and no method
# sets authorization_scopes. With scopes API Gateway would require an ACCESS
# token, which carries no custom:tenant_id claim. The handler still verifies the
# claim itself (common.auth); the authorizer is the first gate, not the only one.
#
# Routes (the backend contract):
#   POST /assessments/upload-url                   -> upload_url
#   POST /assessments/{assessment_id}/start        -> assessment_start
#   GET  /assessments                              -> assessment_list
#   GET  /assessments/{assessment_id}              -> assessment_get
#   GET  /assessments/{assessment_id}/report/{report_format} -> report_url
#   DELETE /assessments/{assessment_id}            -> assessment_delete
#   POST, GET /connections                         -> connections
#   DELETE /connections/{connection_id}            -> connections
#   POST /connections/{connection_id}/test         -> connections
#   POST /connections/{connection_id}/assessments  -> connections
#
# Request validation here is a first filter. API Gateway validates a body only
# when its Content-Type is application/json, so the handlers' own strict
# schemas (rule 5) stay authoritative, and nothing relies on this layer alone.

locals {
  api_routes = {
    upload_url = {
      function        = "upload_url"
      method          = "POST"
      path            = "/assessments/upload-url"
      resource_id     = aws_api_gateway_resource.upload_url.id
      model           = aws_api_gateway_model.upload_request.name
      path_parameters = []
    }
    assessment_start = {
      function        = "assessment_start"
      method          = "POST"
      path            = "/assessments/*/start"
      resource_id     = aws_api_gateway_resource.start.id
      model           = aws_api_gateway_model.start_request.name
      path_parameters = ["assessment_id"]
    }
    # No parameters: the window is fixed and the tenant comes from the ID token.
    assessment_list = {
      function        = "assessment_list"
      method          = "GET"
      path            = "/assessments"
      resource_id     = aws_api_gateway_resource.assessments.id
      model           = null
      path_parameters = []
    }
    assessment_get = {
      function        = "assessment_get"
      method          = "GET"
      path            = "/assessments/*"
      resource_id     = aws_api_gateway_resource.assessment.id
      model           = null
      path_parameters = ["assessment_id"]
    }
    assessment_delete = {
      function        = "assessment_delete"
      method          = "DELETE"
      path            = "/assessments/*"
      resource_id     = aws_api_gateway_resource.assessment.id
      model           = null
      path_parameters = ["assessment_id"]
    }
    report_url = {
      function        = "report_url"
      method          = "GET"
      path            = "/assessments/*/report/*"
      resource_id     = aws_api_gateway_resource.report_format.id
      model           = null
      path_parameters = ["assessment_id", "report_format"]
    }
    connection_create = {
      function        = "connections"
      method          = "POST"
      path            = "/connections"
      resource_id     = aws_api_gateway_resource.connections.id
      model           = aws_api_gateway_model.connection_request.name
      path_parameters = []
    }
    connection_list = {
      function        = "connections"
      method          = "GET"
      path            = "/connections"
      resource_id     = aws_api_gateway_resource.connections.id
      model           = null
      path_parameters = []
    }
    connection_delete = {
      function        = "connections"
      method          = "DELETE"
      path            = "/connections/*"
      resource_id     = aws_api_gateway_resource.connection.id
      model           = null
      path_parameters = ["connection_id"]
    }
    # The body of the next two is empty: the handler refuses any field.
    connection_test = {
      function        = "connections"
      method          = "POST"
      path            = "/connections/*/test"
      resource_id     = aws_api_gateway_resource.connection_test.id
      model           = null
      path_parameters = ["connection_id"]
    }
    connection_read = {
      function        = "connections"
      method          = "POST"
      path            = "/connections/*/assessments"
      resource_id     = aws_api_gateway_resource.connection_assessments.id
      model           = null
      path_parameters = ["connection_id"]
    }
  }

  # Resources that answer a CORS preflight, with the methods they allow.
  cors_resources = {
    assessments = {
      resource_id = aws_api_gateway_resource.assessments.id
      methods     = "GET,OPTIONS"
    }
    upload_url = {
      resource_id = aws_api_gateway_resource.upload_url.id
      methods     = "POST,OPTIONS"
    }
    start = {
      resource_id = aws_api_gateway_resource.start.id
      methods     = "POST,OPTIONS"
    }
    assessment = {
      resource_id = aws_api_gateway_resource.assessment.id
      methods     = "GET,DELETE,OPTIONS"
    }
    report_format = {
      resource_id = aws_api_gateway_resource.report_format.id
      methods     = "GET,OPTIONS"
    }
    connections = {
      resource_id = aws_api_gateway_resource.connections.id
      methods     = "GET,POST,OPTIONS"
    }
    connection = {
      resource_id = aws_api_gateway_resource.connection.id
      methods     = "DELETE,OPTIONS"
    }
    connection_test = {
      resource_id = aws_api_gateway_resource.connection_test.id
      methods     = "POST,OPTIONS"
    }
    connection_assessments = {
      resource_id = aws_api_gateway_resource.connection_assessments.id
      methods     = "POST,OPTIONS"
    }
  }
}

resource "aws_api_gateway_rest_api" "this" {
  name        = "${var.name_prefix}-api"
  description = "MigrateIQ assessment API"

  endpoint_configuration {
    types = ["REGIONAL"]
  }

  # The default for a Regional API accepts TLS 1.0 and 1.1. AWS does not move an
  # existing API from that default to the legacy TLS_1_2 policy, so this is an
  # enhanced policy (TLS 1.2 and 1.3), which needs an endpoint access mode.
  security_policy      = "SecurityPolicy_TLS13_1_2_PFS_PQ_2025_09"
  endpoint_access_mode = "BASIC"

  # A policy change takes about 15 minutes.
  timeouts {
    update = "30m"
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_api_gateway_authorizer" "cognito" {
  name                             = "${var.name_prefix}-cognito"
  rest_api_id                      = aws_api_gateway_rest_api.this.id
  type                             = "COGNITO_USER_POOLS"
  provider_arns                    = [var.user_pool_arn]
  identity_source                  = "method.request.header.Authorization"
  authorizer_result_ttl_in_seconds = 60
}

# --- Resources --------------------------------------------------------------

resource "aws_api_gateway_resource" "assessments" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_rest_api.this.root_resource_id
  path_part   = "assessments"
}

resource "aws_api_gateway_resource" "upload_url" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.assessments.id
  path_part   = "upload-url"
}

resource "aws_api_gateway_resource" "assessment" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.assessments.id
  path_part   = "{assessment_id}"
}

resource "aws_api_gateway_resource" "start" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.assessment.id
  path_part   = "start"
}

resource "aws_api_gateway_resource" "report" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.assessment.id
  path_part   = "report"
}

# The handler accepts exactly "pdf" or "csv" (common.http.path_choice).
resource "aws_api_gateway_resource" "report_format" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.report.id
  path_part   = "{report_format}"
}

resource "aws_api_gateway_resource" "connections" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_rest_api.this.root_resource_id
  path_part   = "connections"
}

resource "aws_api_gateway_resource" "connection" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.connections.id
  path_part   = "{connection_id}"
}

resource "aws_api_gateway_resource" "connection_test" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.connection.id
  path_part   = "test"
}

resource "aws_api_gateway_resource" "connection_assessments" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.connection.id
  path_part   = "assessments"
}

# --- Request validation -----------------------------------------------------

resource "aws_api_gateway_request_validator" "all" {
  name                        = "${var.name_prefix}-body-and-parameters"
  rest_api_id                 = aws_api_gateway_rest_api.this.id
  validate_request_body       = true
  validate_request_parameters = true
}

# Exact field sets, no unknown fields, bounded sizes. These mirror
# backend/src/migrateiq/services/validation.py, which stays authoritative.
resource "aws_api_gateway_model" "upload_request" {
  rest_api_id  = aws_api_gateway_rest_api.this.id
  name         = "UploadRequest"
  description  = "Body of POST /assessments/upload-url"
  content_type = "application/json"

  schema = jsonencode({
    "$schema"            = "http://json-schema.org/draft-04/schema#"
    title                = "UploadRequest"
    type                 = "object"
    additionalProperties = false
    required             = ["file_name", "size", "content_type"]
    properties = {
      file_name = {
        type      = "string"
        minLength = 1
        maxLength = 255
      }
      size = {
        type    = "integer"
        minimum = 1
        # An Azure or Google Cloud inventory file. The Lambda has the lower limits of the others.
        maximum = 20971520
      }
      content_type = {
        type = "string"
        enum = [
          "text/csv",
          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          "application/json",
        ]
      }
      # Only for an Azure or Google Cloud inventory file. The Lambda refuses it with another content type.
      source = {
        type = "string"
        enum = ["azure", "gcp"]
      }
    }
  })
}

resource "aws_api_gateway_model" "start_request" {
  rest_api_id  = aws_api_gateway_rest_api.this.id
  name         = "StartRequest"
  description  = "Body of POST /assessments/{assessment_id}/start"
  content_type = "application/json"

  schema = jsonencode({
    "$schema" = "http://json-schema.org/draft-04/schema#"
    title     = "StartRequest"
    oneOf = [
      # A server list.
      {
        type                 = "object"
        additionalProperties = false
        required             = ["current_monthly_cost", "region"]
        properties = {
          current_monthly_cost = {
            type      = "string"
            minLength = 1
            maxLength = 32
          }
          # The Lambda checks it against the Regions it has prices for.
          region = {
            type      = "string"
            minLength = 1
            maxLength = 32
          }
        }
      },
      # An AWS inventory file: {}, or the move to compare. The Lambda checks that the body fits
      # the stored file, and the Regions.
      {
        type                 = "object"
        additionalProperties = false
        properties = {
          move = {
            type                 = "object"
            additionalProperties = false
            required             = ["target_region", "account", "both_sides_days"]
            properties = {
              target_region = {
                type      = "string"
                minLength = 1
                maxLength = 32
              }
              account = {
                type = "string"
                enum = ["same", "other"]
              }
              both_sides_days = {
                type    = "integer"
                minimum = 0
                maximum = 365
              }
              source_regions = {
                type        = "array"
                minItems    = 1
                maxItems    = 35
                uniqueItems = true
                items = {
                  type      = "string"
                  minLength = 1
                  maxLength = 32
                }
              }
            }
          }
        }
      },
      # An Azure or Google Cloud inventory file. {} is the form above, also for this one: the
      # Lambda accepts it when the Region is stored already.
      {
        type                 = "object"
        additionalProperties = false
        required             = ["target_region"]
        properties = {
          target_region = {
            type      = "string"
            minLength = 1
            maxLength = 32
          }
        }
      },
    ]
  })
}

resource "aws_api_gateway_model" "connection_request" {
  rest_api_id  = aws_api_gateway_rest_api.this.id
  name         = "ConnectionRequest"
  description  = "Body of POST /connections"
  content_type = "application/json"

  schema = jsonencode({
    "$schema"            = "http://json-schema.org/draft-04/schema#"
    title                = "ConnectionRequest"
    type                 = "object"
    additionalProperties = false
    required             = ["account_id", "label"]
    properties = {
      account_id = {
        type    = "string"
        pattern = "^[0-9]{12}$"
      }
      label = {
        type      = "string"
        minLength = 1
        maxLength = 64
      }
    }
  })
}

# --- Methods ----------------------------------------------------------------

resource "aws_api_gateway_method" "api" {
  for_each = local.api_routes

  rest_api_id          = aws_api_gateway_rest_api.this.id
  resource_id          = each.value.resource_id
  http_method          = each.value.method
  authorization        = "COGNITO_USER_POOLS"
  authorizer_id        = aws_api_gateway_authorizer.cognito.id
  request_validator_id = aws_api_gateway_request_validator.all.id
  request_models       = each.value.model == null ? {} : { "application/json" = each.value.model }
  request_parameters   = { for name in each.value.path_parameters : "method.request.path.${name}" => true }
}

resource "aws_api_gateway_integration" "api" {
  for_each = local.api_routes

  rest_api_id             = aws_api_gateway_rest_api.this.id
  resource_id             = each.value.resource_id
  http_method             = aws_api_gateway_method.api[each.key].http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST"
  uri                     = aws_lambda_function.function[each.value.function].invoke_arn
}

# --- CORS preflight ---------------------------------------------------------
# A browser sends OPTIONS without credentials, so this is the one method with
# no authorizer. It is a MOCK integration: no Lambda runs, no data is read, and
# it is created only when an app origin is set.

resource "aws_api_gateway_method" "options" {
  #checkov:skip=CKV_AWS_59: A CORS preflight carries no credentials, so it cannot be authorized. It is a MOCK integration that returns headers only.
  #checkov:skip=CKV2_AWS_53: A preflight has no body or parameters to validate.
  for_each = var.allowed_origin == "" ? {} : local.cors_resources

  rest_api_id   = aws_api_gateway_rest_api.this.id
  resource_id   = each.value.resource_id
  http_method   = "OPTIONS"
  authorization = "NONE"
}

resource "aws_api_gateway_integration" "options" {
  for_each = aws_api_gateway_method.options

  rest_api_id = aws_api_gateway_rest_api.this.id
  resource_id = each.value.resource_id
  http_method = each.value.http_method
  type        = "MOCK"

  request_templates = {
    "application/json" = jsonencode({ statusCode = 204 })
  }
}

resource "aws_api_gateway_method_response" "options" {
  for_each = aws_api_gateway_method.options

  rest_api_id = aws_api_gateway_rest_api.this.id
  resource_id = each.value.resource_id
  http_method = each.value.http_method
  status_code = "204"

  response_parameters = {
    "method.response.header.Access-Control-Allow-Origin"  = true
    "method.response.header.Access-Control-Allow-Methods" = true
    "method.response.header.Access-Control-Allow-Headers" = true
    "method.response.header.Access-Control-Max-Age"       = true
    "method.response.header.Vary"                         = true
    "method.response.header.Strict-Transport-Security"    = true
    "method.response.header.X-Content-Type-Options"       = true
  }
}

resource "aws_api_gateway_integration_response" "options" {
  for_each = aws_api_gateway_method.options

  rest_api_id = aws_api_gateway_rest_api.this.id
  resource_id = each.value.resource_id
  http_method = each.value.http_method
  status_code = aws_api_gateway_method_response.options[each.key].status_code

  response_parameters = {
    "method.response.header.Access-Control-Allow-Origin"  = "'${var.allowed_origin}'"
    "method.response.header.Access-Control-Allow-Methods" = "'${local.cors_resources[each.key].methods}'"
    "method.response.header.Access-Control-Allow-Headers" = "'Authorization,Content-Type'"
    "method.response.header.Access-Control-Max-Age"       = "'600'"
    "method.response.header.Vary"                         = "'Origin'"
    "method.response.header.Strict-Transport-Security"    = "'max-age=63072000; includeSubDomains'"
    "method.response.header.X-Content-Type-Options"       = "'nosniff'"
  }

  depends_on = [aws_api_gateway_integration.options]
}

# --- Errors from API Gateway itself ----------------------------------------
# Rejected tokens, failed validation and throttling answer here, before any
# Lambda runs. Generic body plus a correlation ID, never the default message
# that can echo the reason (rule 7).

# The correlation ID is also sent as a header, and both it and Retry-After are
# exposed so the browser app (another origin) can read them.
locals {
  gateway_error_headers = merge(
    {
      "gatewayresponse.header.X-Correlation-Id"          = "context.requestId"
      "gatewayresponse.header.Strict-Transport-Security" = "'max-age=63072000; includeSubDomains'"
      "gatewayresponse.header.X-Content-Type-Options"    = "'nosniff'"
    },
    local.cors_enabled ? {
      "gatewayresponse.header.Access-Control-Allow-Origin"   = "'${var.allowed_origin}'"
      "gatewayresponse.header.Access-Control-Expose-Headers" = "'X-Correlation-Id, Retry-After'"
      "gatewayresponse.header.Vary"                          = "'Origin'"
    } : {},
  )
}

resource "aws_api_gateway_gateway_response" "client_error" {
  rest_api_id   = aws_api_gateway_rest_api.this.id
  response_type = "DEFAULT_4XX"

  response_templates = {
    "application/json" = "{\"error\":\"request_rejected\",\"correlation_id\":\"$context.requestId\"}"
  }

  response_parameters = local.gateway_error_headers
}

resource "aws_api_gateway_gateway_response" "server_error" {
  rest_api_id   = aws_api_gateway_rest_api.this.id
  response_type = "DEFAULT_5XX"

  response_templates = {
    "application/json" = "{\"error\":\"internal_error\",\"correlation_id\":\"$context.requestId\"}"
  }

  response_parameters = local.gateway_error_headers
}

# --- Deployment and stage ---------------------------------------------------

resource "aws_api_gateway_deployment" "this" {
  rest_api_id = aws_api_gateway_rest_api.this.id

  # A new deployment whenever the API definition changes. The list names the
  # settable fields of every definition resource (resources, methods,
  # integrations, authorizer, validator, models, gateway responses, method and
  # integration responses), not whole objects, so computed attributes cannot
  # cause a redeploy and a changed field cannot be missed. A test checks that
  # every such resource type appears here.
  triggers = {
    redeployment = sha1(jsonencode([
      aws_api_gateway_rest_api.this.security_policy,
      aws_api_gateway_rest_api.this.endpoint_access_mode,
      [for r in [aws_api_gateway_resource.assessments, aws_api_gateway_resource.upload_url, aws_api_gateway_resource.assessment, aws_api_gateway_resource.start, aws_api_gateway_resource.report, aws_api_gateway_resource.report_format, aws_api_gateway_resource.connections, aws_api_gateway_resource.connection, aws_api_gateway_resource.connection_test, aws_api_gateway_resource.connection_assessments] : [r.parent_id, r.path_part]],
      [for m in aws_api_gateway_method.api : [m.resource_id, m.http_method, m.authorization, m.authorizer_id, m.request_validator_id, m.request_models, m.request_parameters]],
      [for i in aws_api_gateway_integration.api : [i.resource_id, i.http_method, i.type, i.integration_http_method, i.uri]],
      [aws_api_gateway_authorizer.cognito.type, aws_api_gateway_authorizer.cognito.provider_arns, aws_api_gateway_authorizer.cognito.identity_source, aws_api_gateway_authorizer.cognito.authorizer_result_ttl_in_seconds],
      [aws_api_gateway_request_validator.all.validate_request_body, aws_api_gateway_request_validator.all.validate_request_parameters],
      [aws_api_gateway_model.upload_request.schema, aws_api_gateway_model.start_request.schema, aws_api_gateway_model.connection_request.schema],
      [for r in [aws_api_gateway_gateway_response.client_error, aws_api_gateway_gateway_response.server_error] : [r.response_type, r.status_code, r.response_templates, r.response_parameters]],
      [for m in aws_api_gateway_method.options : [m.resource_id, m.http_method, m.authorization]],
      [for i in aws_api_gateway_integration.options : [i.resource_id, i.http_method, i.type, i.request_templates]],
      [for r in aws_api_gateway_method_response.options : [r.resource_id, r.http_method, r.status_code, r.response_parameters]],
      [for r in aws_api_gateway_integration_response.options : [r.resource_id, r.http_method, r.status_code, r.response_parameters]],
    ]))
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_api_gateway_stage" "this" {
  #checkov:skip=CKV_AWS_73: Stage tracing is off; the functions trace themselves (Lambda active tracing).
  #checkov:skip=CKV_AWS_120: Caching is not used; responses are tenant specific.
  #checkov:skip=CKV2_AWS_51: A client certificate only matters for a backend that checks it; the backend is Lambda.
  #checkov:skip=CKV2_AWS_4: Execution logging is off on purpose (no bodies in logs); access logs and metrics are on.
  rest_api_id   = aws_api_gateway_rest_api.this.id
  deployment_id = aws_api_gateway_deployment.this.id
  stage_name    = var.stage_name
  description   = "Deployment of ${var.name_prefix}"

  xray_tracing_enabled  = false
  cache_cluster_enabled = false

  # Metadata only: no request or response body, no query string, no token and
  # no identity claims. The resource path is the template, not the actual path,
  # so assessment IDs are not logged here. sourceIp is personal data (rule 7):
  # it is kept for abuse investigation and goes with the log group's retention
  # (log_retention_days, 365 by default); drop the field if that is not wanted.
  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.api_access.arn
    format = jsonencode({
      requestId          = "$context.requestId"
      requestTime        = "$context.requestTime"
      httpMethod         = "$context.httpMethod"
      resourcePath       = "$context.resourcePath"
      status             = "$context.status"
      protocol           = "$context.protocol"
      responseLength     = "$context.responseLength"
      sourceIp           = "$context.identity.sourceIp"
      integrationLatency = "$context.integrationLatency"
      responseLatency    = "$context.responseLatency"
      errorType          = "$context.error.responseType"
      wafResponseCode    = "$context.wafResponseCode"
    })
  }
}

# Execution logging is off and bodies are never logged. Metrics are on.
resource "aws_api_gateway_method_settings" "all" {
  #checkov:skip=CKV_AWS_225: Caching is not used; responses are tenant specific.
  rest_api_id = aws_api_gateway_rest_api.this.id
  stage_name  = aws_api_gateway_stage.this.stage_name
  method_path = "*/*"

  settings {
    metrics_enabled        = true
    logging_level          = "OFF"
    data_trace_enabled     = false
    caching_enabled        = false
    throttling_rate_limit  = var.api_throttle_rate_limit
    throttling_burst_limit = var.api_throttle_burst_limit
  }
}

# Off by default: the apply role has no apigateway permission on /usageplans
# yet (bootstrap gap). Methods carry no API key, so the plan limits nothing
# until per-tenant keys exist (docs/product-plan.md section 7).
resource "aws_api_gateway_usage_plan" "this" {
  count = var.create_usage_plan ? 1 : 0

  name        = "${var.name_prefix}-api"
  description = "Request limits for the ${var.name_prefix} API"

  api_stages {
    api_id = aws_api_gateway_rest_api.this.id
    stage  = aws_api_gateway_stage.this.stage_name
  }

  throttle_settings {
    rate_limit  = var.usage_plan_throttle_rate_limit
    burst_limit = var.usage_plan_throttle_burst_limit
  }

  quota_settings {
    limit  = var.usage_plan_quota_limit
    period = "DAY"
  }
}
