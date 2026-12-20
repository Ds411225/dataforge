// Shared library: chamadas à API do DataForge a partir de qualquer Jenkinsfile.
import groovy.json.JsonSlurperClassic

def call(String method, String path, String body = null, String idemKey = null, String user = null) {
  def headers = [[name: 'X-User', value: user ?: (env.BUILD_USER_ID ?: 'jenkins')]]
  if (idemKey) { headers << [name: 'Idempotency-Key', value: idemKey] }
  def resp = httpRequest(url: "${env.DATAFORGE_URL}${path}", httpMode: method, requestBody: body ?: '',
                         contentType: 'APPLICATION_JSON', customHeaders: headers, validResponseCodes: '100:599')
  def parsed = resp.content ? new JsonSlurperClassic().parseText(resp.content) : [:]
  if (resp.status == 422 && parsed.violations) { return [allowed: false, violations: parsed.violations] }
  if (resp.status >= 400) { error("DataForge ${method} ${path} -> ${resp.status}: ${resp.content}") }
  return parsed
}

def waitReady(String id, int timeoutSeconds) {
  def rec = null
  timeout(time: timeoutSeconds, unit: 'SECONDS') {
    waitUntil(initialRecurrencePeriod: 2000) {
      rec = call('GET', "/databases/${id}")
      if (rec.state == 'FAILED') { error("Provisionamento falhou: ${rec.error}") }
      return rec.state == 'READY'
    }
  }
  return rec
}
