#!/usr/bin/env bash
# Snapshot a domain's public DNS records before moving nameservers.
# Cloudflare's import only finds records it can guess, so compare its list
# against this one. Anything missing (often mail: MX, SPF, DKIM, autodiscover) breaks silently.
#
#   tools/dns_inventory.sh example.com [extra-subdomain ...] > migration/dns-before.txt
#
# Read-only: it only runs `dig` queries.
set -euo pipefail
domain="${1:?usage: $0 example.com [extra-subdomain ...]}"
shift || true

subs=(@ www mail webmail autodiscover lyncdiscover sip enterpriseregistration enterpriseenrollment
      selector1._domainkey selector2._domainkey google._domainkey k1._domainkey s1._domainkey s2._domainkey
      default._domainkey dkim._domainkey mx._domainkey protonmail._domainkey fm1._domainkey fm2._domainkey fm3._domainkey
      _dmarc _mta-sts mta-sts _smtp._tls _autodiscover._tcp _sip._tls _sipfederationtls._tcp
      blog shop status docs app api ftp vpn remote calendar "$@")
types=(A AAAA CNAME MX TXT NS CAA SRV)

echo "# DNS inventory for $domain ($(date -u +%Y-%m-%dT%H:%MZ))"
echo "# nameservers: $(dig +short NS "$domain" | tr '\n' ' ')"
printf '%-40s %-6s %s\n' NAME TYPE VALUE
for s in "${subs[@]}"; do
  name=$([[ $s == @ ]] && echo "$domain" || echo "$s.$domain")
  for t in "${types[@]}"; do
    # skip NS for subdomains and CNAME at the apex
    [[ $t == NS && $s != @ ]] && continue
    [[ $t == CNAME && $s == @ ]] && continue
    dig +short "$t" "$name" 2>/dev/null | while read -r v; do
      [[ -z $v ]] && continue
      # CNAME targets also show up in A/AAAA answers; keep only the CNAME line
      if [[ $t != CNAME && $(dig +short CNAME "$name") != "" ]]; then continue; fi
      printf '%-40s %-6s %s\n' "$name" "$t" "$v"
    done
  done
done
