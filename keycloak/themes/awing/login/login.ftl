<#-- AWING SSO login page, matching Website 2.0 Login Popup design. -->
<!DOCTYPE html>
<html lang="${locale.currentLanguageTag}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>${msg("awingTitle")} AWING</title>
  <link rel="stylesheet" href="${url.resourcesPath}/css/login.css">
</head>
<body>
<main class="awing-card">
  <section class="awing-brand">
    <div class="awing-logo">AWING</div>
    <h1>${msg("awingHeadline")}</h1>
    <p>${msg("awingSub")}</p>
    <ul>
      <li>${msg("awingBenefit1")}</li>
      <li>${msg("awingBenefit2")}</li>
      <li>${msg("awingBenefit3")}</li>
    </ul>
  </section>
  <section class="awing-form">
    <p class="awing-eyebrow">${msg("awingEyebrow")}</p>
    <h2>${msg("awingTitle")}</h2>
    <p class="awing-desc">${msg("awingDesc")}</p>
    <#if message?has_content && (message.type != 'warning' || !isAppInitiatedAction??)>
      <div class="awing-alert awing-alert-${message.type}">${kcSanitize(message.summary)?no_esc}</div>
    </#if>
    <#if social.providers?? && social.providers?size gt 0>
      <#list social.providers as p>
        <a class="awing-social awing-social-primary" href="${p.loginUrl}"><#if p.alias == 'google'>${msg("awingGoogle")}<#else>${p.displayName!p.alias}</#if></a>
      </#list>
    </#if>
    <div class="awing-divider"><span>${msg("awingOr")}</span></div>
    <details class="awing-account">
      <summary>${msg("awingAccountToggle")}</summary>
    <form id="kc-form-login" action="${url.loginAction}" method="post">
      <label for="username">${msg("usernameOrEmail")}</label>
      <input id="username" name="username" type="text" autocomplete="username" autofocus
             value="${(login.username!'')?html}" aria-invalid="<#if messagesPerField.existsError('username','password')>true</#if>">
      <label for="password">${msg("password")}</label>
      <input id="password" name="password" type="password" autocomplete="current-password"
             aria-invalid="<#if messagesPerField.existsError('username','password')>true</#if>">
      <#if messagesPerField.existsError('username','password')>
        <p class="awing-error">${kcSanitize(messagesPerField.getFirstError('username','password'))?no_esc}</p>
      </#if>
      <input type="hidden" name="credentialId" value="${(auth.selectedCredential!'')?html}">
      <button class="awing-submit" type="submit">${msg("doLogIn")}</button>
    </form>
    </details>
  </section>
</main>
</body>
</html>
