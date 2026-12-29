import { defineRailway, project, service, volume } from "railway/iac";

export default defineRailway(() => {
  const botECheckoutVolume = volume("bot-e-checkout-volume", { alerts: { usage: { "100": {}, "80": {}, "95": {} } }, allowOnlineResize: true, region: "iad", sizeMB: 500 });
  const botECheckout = service("bot-e-checkout", {
    build: { buildEnvironment: "V3", builder: "DOCKERFILE" },
    healthcheck: "/healthz",
    healthcheckTimeout: 120,
    replicas: { "iad": 1 },
    volumeMounts: { "/dados": botECheckoutVolume },
  });

  return project("lume-ebooks", {
    variables: { managed: false },
    resources: [botECheckout, botECheckoutVolume],
  });
});
