import type { NotificationEventItem } from "@/components/notifications/NotificationEventList";

export type IspMeNotificationKey =
  | "mikrotikOnboarded"
  | "mikrotikUnreachable"
  | "mikrotikNoInternet"
  | "clientCannotSurf"
  | "clientsMoved"
  | "massDisconnect"
  | "uplinkRenewalNear"
  | "usageLimitHit"
  | "subscriptionEnding"
  | "communicationsFailed"
  | "paymentsFailed"
  | "serverUnreachable";

export type IspClientNotificationKey =
  | "accountCreated"
  | "ticketReceived"
  | "technicianAssigned"
  | "ticketUpdated"
  | "ticketResolved"
  | "ticketFailed"
  | "subscriptionEnding"
  | "subscriptionExpired"
  | "paymentReceived"
  | "accountActivated"
  | "accountPaused"
  | "accessAdjusted"
  | "maintenance";

export type IspHotspotNotificationKey =
  | "sessionEnding"
  | "sessionExpired"
  | "paymentReceived"
  | "voucherActivated"
  | "maintenance";

export type IspEmployeeNotificationKey =
  | "employeeWelcome"
  | "ticketAssigned"
  | "ticketUpdated"
  | "clientOnline"
  | "clientCannotSurf"
  | "clientExpired";

export type CompanyNotificationKey =
  | "serverUnreachable"
  | "mikrotikUnreachable"
  | "mikrotikAdded"
  | "ispRegistered"
  | "systemPerformance"
  | "communicationsFailed"
  | "paymentsFailed";

export const meNotificationEvents: NotificationEventItem<IspMeNotificationKey>[] = [
  {
    key: "mikrotikOnboarded",
    label: "A MikroTik is successfully onboarded",
    detail: "Alert when a router finishes onboarding and comes under management.",
    channel: "push",
    placeholders: ["router", "site"],
    defaultMessage: "Router {router} at {site} was onboarded and is under management.",
    group: "Routers & network",
  },
  {
    key: "mikrotikUnreachable",
    label: "The system cannot communicate with a MikroTik",
    detail: "Alert when a router fails health checks or disconnects.",
    channel: "push",
    placeholders: ["router", "reason"],
    defaultMessage: "{router} is unreachable: {reason}.",
    group: "Routers & network",
  },
  {
    key: "mikrotikNoInternet",
    label: "There is no internet on a MikroTik",
    detail: "Alert when a router is reachable but its uplinks have no internet.",
    channel: "push",
    placeholders: ["router"],
    defaultMessage: "{router} is online but has no internet on its uplinks.",
    group: "Routers & network",
  },
  {
    key: "uplinkRenewalNear",
    label: "An uplink account is near renewal",
    detail: "Alert within three days of a registered MikroTik uplink cycle ending.",
    channel: "push",
    placeholders: ["router", "provider", "expiry", "days"],
    defaultMessage: "{router} uplink {provider} renews on {expiry} ({days} day(s) left).",
    group: "Routers & network",
  },
  {
    key: "usageLimitHit",
    label: "A MikroTik hits a usage limit",
    detail: "Alert when daily or monthly traffic on a router crosses the limit you set.",
    channel: "push",
    placeholders: ["router", "period", "limit", "used"],
    defaultMessage: "{router} hit the {period} usage limit of {limit} ({used} used).",
    group: "Routers & network",
  },
  {
    key: "clientCannotSurf",
    label: "A client cannot surf",
    detail: "Alert when a subscriber is connected but cannot reach the internet.",
    channel: "push",
    placeholders: ["name", "router"],
    defaultMessage: "{name} on {router} is connected but cannot surf.",
    group: "Clients",
  },
  {
    key: "clientsMoved",
    label: "Clients are moved between MikroTiks",
    detail: "Alert when PPPoE clients are transferred from one MikroTik to another on Import Clients.",
    channel: "push",
    placeholders: ["count", "from", "to"],
    defaultMessage: "{count} client(s) moved from {from} to {to}.",
    group: "Clients",
  },
  {
    key: "massDisconnect",
    label: "Many client routers drop at once",
    detail:
      "Alert when a set number of PPPoE clients lose their sessions within minutes of each other — a likely power, AP, or uplink fault. A single drop, or drops spread over time, stays silent.",
    channel: "push",
    placeholders: ["count", "routers", "minutes"],
    defaultMessage:
      "{count} clients on {routers} disconnected within {minutes} minute(s) — check for a power, AP, or uplink fault.",
    group: "Clients",
  },
  {
    key: "subscriptionEnding",
    label: "A client subscription is ending",
    detail: "Alert a day before a PPPoE subscription expires.",
    channel: "push",
    placeholders: ["name", "package", "expiry"],
    defaultMessage: "{name}'s {package} package ends on {expiry}.",
    group: "Clients",
  },
  {
    key: "communicationsFailed",
    label: "The communications API fails",
    detail: "Alert when the SMS, WhatsApp, or email API in use stops working.",
    channel: "push",
    defaultMessage: "The communications API for this account stopped working. Check Communications settings.",
    group: "Account & APIs",
  },
  {
    key: "paymentsFailed",
    label: "The payments API fails",
    detail: "Alert when the payment API in use stops working.",
    channel: "push",
    defaultMessage: "The payments API for this account stopped working. Check payment settings.",
    group: "Account & APIs",
  },
  {
    key: "serverUnreachable",
    label: "The app cannot communicate with the servers",
    detail: "Alert when this portal loses contact with the account service.",
    channel: "push",
    defaultMessage: "This portal lost contact with the account service. Check connectivity and try again.",
    group: "Account & APIs",
  },
];

export const clientNotificationEvents: NotificationEventItem<IspClientNotificationKey>[] = [
  {
    key: "accountCreated",
    label: "Their account is created",
    detail:
      "Message the PPPoE subscriber when a new account is registered, with the payment link that activates it once they pay.",
    channel: "sms",
    placeholders: ["name", "package", "speed", "username", "password", "amount", "link", "ssid", "wifiPassword", "location", "where"],
    defaultMessage:
      "Hi {name}, your {package} ({speed}) account has been created{where}. PPPoE username: {username}, password: {password}. Pay KSh {amount} to activate it: {link}",
    group: "Account",
  },
  {
    key: "accountActivated",
    label: "Their account is activated",
    detail: "Welcome the PPPoE subscriber when a new account or package starts.",
    channel: "sms",
    placeholders: ["name", "package", "speed", "expiry", "username", "password", "ssid", "wifiPassword", "location", "where"],
    defaultMessage:
      "Welcome {name}. Your {package} ({speed}) account{where} is now active until {expiry}. PPPoE username: {username}, password: {password}.",
    group: "Account",
  },
  {
    key: "accountPaused",
    label: "Their account is paused",
    detail: "Tell the PPPoE subscriber when their line is paused or restricted.",
    channel: "sms",
    placeholders: ["name"],
    defaultMessage: "Hi {name}, your internet account has been paused. Contact support if you need it restored.",
    group: "Account",
  },
  {
    key: "accessAdjusted",
    label: "Their access days are adjusted",
    detail: "Message the PPPoE subscriber when staff add or remove days on their account without a payment.",
    channel: "sms",
    placeholders: ["name", "days", "package", "expiry"],
    defaultMessage:
      "Hi {name}, your {package} access was adjusted by {days} day(s) — it now runs until {expiry}.",
    group: "Account",
  },
  {
    key: "subscriptionEnding",
    label: "Their subscription is ending",
    detail: "Message the PPPoE subscriber a day before their package expires, with a payment link.",
    channel: "sms",
    placeholders: ["name", "package", "expiry", "link", "amount"],
    defaultMessage:
      "Hi {name}, your {package} subscription ends on {expiry}. Pay now to renew before service stops: {link}",
    group: "Billing",
  },
  {
    key: "subscriptionExpired",
    label: "Their subscription has expired",
    detail: "Message the PPPoE subscriber when their package ends, with a payment link to reconnect.",
    channel: "sms",
    placeholders: ["name", "package", "link", "amount"],
    defaultMessage:
      "Hi {name}, your {package} subscription has expired and service has stopped. Pay here to reconnect: {link}",
    group: "Billing",
  },
  {
    key: "paymentReceived",
    label: "A payment is received",
    detail: "Confirm the payment and renewed expiry after a successful top-up.",
    channel: "sms",
    placeholders: ["name", "amount", "package", "expiry"],
    defaultMessage:
      "Hi {name}, payment of KSh {amount} received. Your {package} package is active until {expiry}.",
    group: "Billing",
  },
  {
    key: "ticketReceived",
    label: "Their ticket is received",
    detail:
      "Message the client as soon as a fault or onboarding ticket is filed for them — staff-filed tickets stay quiet until an approver signs off.",
    channel: "sms",
    placeholders: ["name", "ticket", "request", "visit", "phone", "location", "package", "date", "details"],
    defaultMessage:
      "Hi {name}, we have received your {ticket}: {request}. {visit}A technician will be assigned shortly.",
    group: "Support & maintenance",
  },
  {
    key: "technicianAssigned",
    label: "A technician is allocated to their ticket",
    detail:
      "Message the client when a technician picks up or is allocated to their onboarding or support ticket.",
    channel: "sms",
    placeholders: ["name", "technician", "ticket", "request", "visit", "phone", "location", "package", "date", "details"],
    defaultMessage:
      "Hi {name}, a technician, {technician}, has been assigned to your {ticket}: {request}. {visit}They will contact you shortly.",
    group: "Support & maintenance",
  },
  {
    key: "ticketUpdated",
    label: "Their ticket details are edited",
    detail:
      "Message the client when staff edit their open ticket — e.g. a rescheduled visit or corrected location.",
    channel: "sms",
    placeholders: ["name", "ticket", "request", "visit", "phone", "location", "package", "date", "details"],
    defaultMessage:
      "Hi {name}, the details of your {ticket} ({request}) have been updated. {visit}Contact us if anything looks wrong.",
    group: "Support & maintenance",
  },
  {
    key: "ticketResolved",
    label: "Their ticket is closed as successful",
    detail: "Message the client when staff manually close their ticket with a successful outcome.",
    channel: "sms",
    placeholders: ["name", "ticket", "request", "phone", "location", "package", "date", "details"],
    defaultMessage: "Hi {name}, your {ticket} ({request}) has been resolved. Thank you for your patience.",
    group: "Support & maintenance",
  },
  {
    key: "ticketFailed",
    label: "Their ticket is closed as failed",
    detail:
      "Message the client when staff manually close their ticket because the work could not be completed — include {reason} to pass on the captured reason.",
    channel: "sms",
    placeholders: ["name", "ticket", "request", "reason", "phone", "location", "package", "date", "details"],
    defaultMessage:
      "Hi {name}, your {ticket} ({request}) could not be completed. {reason}Please contact us for help.",
    group: "Support & maintenance",
  },
  {
    key: "maintenance",
    label: "There is maintenance (cannot surf)",
    detail: "Message affected PPPoE subscribers when maintenance puts their line in a cannot-surf state.",
    channel: "sms",
    placeholders: ["name", "router"],
    defaultMessage:
      "Hi {name}, maintenance is affecting service on {router}. Surfing may be unavailable until work is finished.",
    group: "Support & maintenance",
  },
];

export const hotspotNotificationEvents: NotificationEventItem<IspHotspotNotificationKey>[] = [
  {
    key: "sessionEnding",
    label: "Their hotspot session is ending",
    detail: "Message the guest before their voucher time runs out.",
    channel: "sms",
    placeholders: ["name", "expiry"],
    defaultMessage: "Hi {name}, your hotspot session ends at {expiry}. Buy more time to stay online.",
    group: "Sessions",
  },
  {
    key: "sessionExpired",
    label: "Their hotspot session has expired",
    detail: "Message the guest when voucher time ends and surfing stops.",
    channel: "sms",
    placeholders: ["name"],
    defaultMessage: "Hi {name}, your hotspot session has expired. Purchase a new voucher to reconnect.",
    group: "Sessions",
  },
  {
    key: "voucherActivated",
    label: "Their voucher is activated",
    detail: "Tell the guest when a voucher is redeemed and surfing starts.",
    channel: "sms",
    placeholders: ["name", "voucher", "package", "expiry"],
    defaultMessage: "Hi {name}, voucher {voucher} for {package} is active until {expiry}. Enjoy your session.",
    group: "Sessions",
  },
  {
    key: "paymentReceived",
    label: "A hotspot payment is received",
    detail: "Confirm the payment by SMS and include the voucher code(s) for the paid device slots.",
    channel: "sms",
    placeholders: ["name", "phone", "package", "amount", "voucher", "vouchers", "receipt", "link", "partners", "company", "thanks"],
    defaultMessage:
      "Payment received for {package} (KSh {amount}).\n\nVouchers: {vouchers}\n{receipt}\n\n{partners}\n\n{thanks}",
    group: "Billing",
  },
  {
    key: "maintenance",
    label: "There is maintenance (cannot surf)",
    detail: "Message affected hotspot guests when maintenance puts their session in a cannot-surf state.",
    channel: "sms",
    placeholders: ["name", "router"],
    defaultMessage:
      "Hi {name}, maintenance is affecting hotspot service on {router}. Surfing may be unavailable until work is finished.",
    group: "Support & maintenance",
  },
];

export const employeeNotificationEvents: NotificationEventItem<IspEmployeeNotificationKey>[] = [
  {
    key: "employeeWelcome",
    label: "They are added to the team",
    detail:
      "Welcome a new staff member with their sign-in code, password, and portal link — sent over SMS, WhatsApp, and email when their account is registered.",
    channel: "sms",
    placeholders: ["name", "company", "role", "loginCode", "password", "link", "approval"],
    defaultMessage:
      "Welcome {name} to {company}! You have been added as {role}. Sign in at {link} — login code {loginCode}, password {password}.{approval}",
    group: "Account",
  },
  {
    key: "ticketAssigned",
    label: "They are assigned a ticket",
    detail: "Message the staff member when an onboarding or fault ticket is allocated to them.",
    channel: "sms",
    placeholders: ["name", "ticket", "client", "phone", "location", "request", "package", "date", "details"],
    defaultMessage:
      "Hi {name}, {ticket} assigned to you — {client}. {details} Open Tickets to work on it.",
    group: "Tickets",
  },
  {
    key: "ticketUpdated",
    label: "A ticket affecting them changes status",
    detail:
      "Message the staff who filed or are working a ticket when its status changes — e.g. when a client's activation closes it.",
    channel: "sms",
    placeholders: ["name", "ticket", "client", "status", "phone", "location", "request", "package", "date", "details"],
    defaultMessage: "Hi {name}, the {ticket} for {client} is now {status}. {details}",
    group: "Tickets",
  },
  {
    key: "clientOnline",
    label: "Their client gets online",
    detail:
      "Message the staff member who brought in the client when the account starts surfing — e.g. after an activation payment.",
    channel: "sms",
    placeholders: ["name", "contact", "client", "phone", "package", "expiry", "location", "where"],
    defaultMessage: "Hi {name}, your client {contact} is online{where} — their {package} account is now surfing.",
    group: "Clients they brought in",
  },
  {
    key: "clientCannotSurf",
    label: "Their client cannot surf",
    detail:
      "Message the staff member who brought in the client when the account is suspended, disconnected, or cancelled.",
    channel: "sms",
    placeholders: ["name", "contact", "client", "phone", "package", "status", "location", "where"],
    defaultMessage: "Hi {name}, your client {contact} cannot surf{where} — their account is {status}.",
    group: "Clients they brought in",
  },
  {
    key: "clientExpired",
    label: "Their client's account expires",
    detail: "Message the staff member who brought in the client when the subscription runs out.",
    channel: "sms",
    placeholders: ["name", "contact", "client", "phone", "package", "expiry", "location", "where"],
    defaultMessage:
      "Hi {name}, the {package} account of your client {contact} expired on {expiry}. Follow up for renewal.",
    group: "Clients they brought in",
  },
];

export const companyNotificationEvents: NotificationEventItem<CompanyNotificationKey>[] = [
  {
    key: "systemPerformance",
    label: "System performance needs attention",
    detail: "Alert when host CPU, memory, disk, or uplink crosses a high threshold.",
    channel: "push",
    placeholders: ["metric", "percent"],
    defaultMessage: "Host {metric} is at {percent}% — check System performance.",
  },
  {
    key: "ispRegistered",
    label: "A new ISP client is registered",
    detail: "Alert when a new ISP signs up and is waiting for review.",
    channel: "push",
    placeholders: ["isp"],
    defaultMessage: "New ISP client {isp} registered and is waiting for review.",
  },
  {
    key: "mikrotikAdded",
    label: "A MikroTik is onboarded",
    detail: "Alert when an ISP client onboards a new router.",
    channel: "push",
    placeholders: ["router", "isp", "site"],
    defaultMessage: "{isp} onboarded router {router} at {site}.",
  },
  {
    key: "serverUnreachable",
    label: "The app cannot communicate with the servers",
    detail: "Alert when this portal loses contact with the account service.",
    channel: "push",
    defaultMessage: "The company portal lost contact with the account service.",
  },
  {
    key: "mikrotikUnreachable",
    label: "The app cannot communicate with MikroTiks",
    detail: "Alert when a managed router stops answering health checks.",
    channel: "push",
    placeholders: ["router", "isp", "reason"],
    defaultMessage: "{router} ({isp}) is unreachable: {reason}.",
  },
  {
    key: "communicationsFailed",
    label: "The communications API fails",
    detail: "Alert when the company SMS, WhatsApp, or email gateway stops working.",
    channel: "push",
    defaultMessage: "The company communications API stopped working. Check company Communications settings.",
  },
  {
    key: "paymentsFailed",
    label: "The payments APIs fail",
    detail: "Alert when the company payment gateway or Daraja credentials stop working.",
    channel: "push",
    defaultMessage: "The company payments API stopped working. Check company payment settings.",
  },
];
