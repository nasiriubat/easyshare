// Renders the API reference from the bundled OpenAPI document. No external requests:
// the validator badge is off, and "Try it out" only talks to this server with the
// token you paste under Authorize (kept in memory for this page only).
(function () {
  "use strict";
  var host = document.getElementById("swagger");
  if (!host || !window.SwaggerUIBundle) return;
  window.SwaggerUIBundle({
    url: host.getAttribute("data-spec"),
    dom_id: "#swagger",
    deepLinking: false,
    validatorUrl: null,
    persistAuthorization: false,
    docExpansion: "list",
    defaultModelsExpandDepth: 0,
    // Its colouring relies on inline styles, which this page's security policy does not allow.
    syntaxHighlight: false,
    // API calls made with "Try it out" never carry the browser session; only the pasted token.
    requestInterceptor: function (request) {
      if (request.url.indexOf("/api/v1/") !== -1) request.credentials = "omit";
      return request;
    }
  });
})();
