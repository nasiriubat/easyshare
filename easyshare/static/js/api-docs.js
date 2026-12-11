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
    },
    // Swagger UI leaves its server list without a name; give it the one shown next to it.
    onComplete: function () {
      var servers = host.querySelector("#servers, select.servers, .servers select");
      if (servers && !servers.getAttribute("aria-label")) servers.setAttribute("aria-label", host.getAttribute("data-servers-label") || "Servers");
    }
  });
})();
