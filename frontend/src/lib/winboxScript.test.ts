import assert from "node:assert/strict";
import { backupName, buildWinboxScript } from "./winboxScript.ts";

const key = `${"A".repeat(43)}=`;
const device = {
  name: 'Tower "West"',
  tunnelIp: "10.88.0.8",
  privateKey: key,
  serverTunnelIp: "10.88.0.1",
  endpoint: "vpn.example.net",
  endpointPort: 51820,
  serverPublicKey: key,
};

const ready = buildWinboxScript(device, "Abcdefghij1234567890");
assert.equal(ready.applicable, true);
assert.ok(ready.script.indexOf("No changes were made.") < ready.script.indexOf("/system backup save"));
assert.ok(ready.script.indexOf("/system backup save") < ready.script.indexOf("/interface wireguard add"));
assert.ok(ready.script.includes('[:typeof [/interface wireguard find]]'));
assert.equal(ready.script.includes("foreach item in=[/interface wireguard find] do={ :set tunnelReady"), false);
assert.ok(ready.script.includes('allowed-address=10.88.0.1/32'));
assert.ok(ready.script.includes('address=10.88.0.8/24 interface=isp-centric'));
assert.equal(ready.script.includes('address=10.88.0.8/32'), false);
assert.ok(ready.script.includes("Step 1/8 cleanup"));
assert.ok(ready.script.includes("address=10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16,10.88.0.0/24"));
assert.ok(ready.script.includes('/user set [find where name="isp-centric"] address='));
assert.equal(ready.script.includes("] allowed-address="), false);
assert.equal(ready.script.includes("0.0.0.0/0"), false);
assert.ok(ready.script.includes("mtu=1380"));
assert.ok(ready.script.includes('password="Abcdefghij1234567890" disabled=no'));
assert.ok(ready.script.includes("comment=isp-centric-conntrack"));
assert.ok(ready.script.includes('remove [find where comment="isp-centric-conntrack"]'));
assert.ok(ready.script.includes('[:resolve "vpn.example.net"]'));
assert.ok(ready.script.includes('policy=read,write,api,test,ftp,reboot'));
assert.ok(ready.script.includes("do { /system backup save"));
assert.equal(ready.script.includes("dst-port=8291"), false);
assert.ok(ready.script.includes('persistent-keepalive=25s'));
assert.ok(ready.script.includes('endpoint-address="vpn.example.net"'));
assert.ok(ready.script.includes("comment=isp-centric-wg-udp"));
assert.ok(ready.script.includes("dst-port=51820 comment=isp-centric-wg-udp"));
assert.equal(ready.script.includes("dst-address=vpn.example.net"), false);
assert.ok(ready.script.includes("isp-centric-watch"));
assert.ok(ready.script.includes("interval=2m"));
assert.ok(ready.script.includes("peers disable"));
assert.ok(ready.script.includes('endpoint-address="vpn.example.net" endpoint-port=51820'));
assert.equal(ready.script.includes('Tower "West"'), false);
assert.equal(backupName('Tower "West"'), "isp-TowerWest");

const byIp = buildWinboxScript({ ...device, endpoint: "203.0.113.10" }, "Abcdefghij1234567890");
assert.equal(byIp.applicable, true);
assert.ok(byIp.script.includes("dst-address=203.0.113.10 dst-port=51820 comment=isp-centric-wg-udp"));

const blocked = buildWinboxScript({ ...device, endpoint: "bad endpoint;" }, "Abcdefghij1234567890");
assert.equal(blocked.applicable, false);
assert.ok(blocked.script.includes(':error "The VPS endpoint is not set. No changes were made."'));
assert.equal(blocked.script.includes("/system backup save"), false);
assert.equal(blocked.script.includes("bad endpoint"), false);

const injected = buildWinboxScript({ ...device, serverPublicKey: `${key}"; /user add` }, "Abcdefghij1234567890");
assert.equal(injected.applicable, false);
assert.equal(injected.script.includes("/user add"), false);

const local = buildWinboxScript({ ...device, serverPublicKey: "", endpoint: "" }, "Abcdefghij1234567890");
assert.equal(local.applicable, true);
assert.equal(local.local, true);
assert.ok(local.script.includes("/interface wireguard add"));
assert.ok(local.script.includes("/user add"));
assert.equal(local.script.includes("/interface wireguard peers add"), false);
assert.ok(local.script.includes("The VPS peer is omitted"));

const second = buildWinboxScript(
  { ...device, tunnelIp: "10.90.0.5", serverTunnelIp: "10.90.0.1" },
  "Abcdefghij1234567890",
);
assert.equal(second.applicable, true);
assert.ok(second.script.includes("allowed-address=10.90.0.1/32"));
assert.ok(second.script.includes("address=10.90.0.5/24 interface=isp-centric"));
assert.ok(second.script.includes("src-address=10.90.0.0/24"));
assert.ok(second.script.includes("dst-address=10.90.0.0/24"));
assert.equal(second.script.includes("10.88.0"), false);

const wrongNet = buildWinboxScript(
  { ...device, tunnelIp: "10.88.0.8", serverTunnelIp: "10.90.0.1" },
  "Abcdefghij1234567890",
);
assert.equal(wrongNet.applicable, false);
assert.ok(wrongNet.script.includes("The tunnel address is not valid"));

console.log("winbox script checks passed");
