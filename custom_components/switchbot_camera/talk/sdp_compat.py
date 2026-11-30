"""In-memory repair of omitted attributes on explicitly selected BUNDLE media.

No keys are generated. Conflicting or unproven membership is refused. aiortc
still validates codecs, ICE, DTLS role, fingerprint and mux after normalization.
"""

REPAIR_CODES = frozenset(
    (
        "COMPAT_MEDIA_MAPPING_UNPROVEN",
        "COMPAT_AUDIO_PT_NOT_OFFERED",
        "COMPAT_TARGET_NOT_BUNDLED",
        "COMPAT_AAC_MAPPING_UNPROVEN",
        "COMPAT_CODEC_MAPPING_UNPROVEN",
        "COMPAT_CODEC_CONFLICT",
        "COMPAT_DIRECTION_CONFLICT",
        "COMPAT_BUNDLE_NOT_EXPLICIT",
        "COMPAT_DUPLICATE_BUNDLE_MID",
        "COMPAT_REJECTED_BUNDLE_MEMBER",
        "COMPAT_UNKNOWN_BUNDLE_MEMBER",
        "COMPAT_BUNDLE_TRANSPORT_CONFLICT_OR_ABSENT",
        "COMPAT_EMPTY_TRANSPORT",
        "COMPAT_DTLS_ROLE_INVALID",
        "COMPAT_NO_COMPLETE_BUNDLE_TRANSPORT",
        "COMPAT_RTCP_MUX_UNPROVEN",
    )
)


class CompatibilityRefused(ValueError):
    def __init__(self, code):
        self.repair_code = code if code in REPAIR_CODES else "COMPAT_UNKNOWN_REFUSAL"
        super().__init__(self.repair_code)


def normalize_bundled_answer(offer, answer):
    def split(text):
        parts = [[]]
        for line in text.splitlines():
            if line.startswith("m="):
                parts.append([])
            parts[-1].append(line)
        return parts

    def values(lines, prefix):
        return [line[len(prefix) :] for line in lines if line.startswith(prefix)]

    offered, received = split(offer), split(answer)
    directions = ("a=sendrecv", "a=sendonly", "a=recvonly", "a=inactive")
    report = {
        "status": "UNCHANGED",
        "derived_mid_indexes": [],
        "derived_transport_indexes": [],
        "derived_mux_indexes": [],
        "defaulted_direction_indexes": [],
        "derived_codec_attributes": [],
    }
    if len(offered) != len(received):
        raise CompatibilityRefused("COMPAT_MEDIA_MAPPING_UNPROVEN")
    # Selected PT comes exclusively from OUR actual offer (including --audio-pt);
    # there is no hard-coded PT110 fallback in answer repair.
    # Codec repair is AAC-only and exact-PT, and only missing attributes may
    # inherit from OUR offer. Explicit incompatible values always fail closed.
    for index, (local, remote) in enumerate(zip(offered[1:], received[1:])):
        if not remote[0].startswith("m=audio ") or remote[0].split()[1] == "0":
            continue
        if local[0].split()[0] != remote[0].split()[0]:
            raise CompatibilityRefused("COMPAT_MEDIA_MAPPING_UNPROVEN")
        local_pts, remote_pts = local[0].split()[3:], remote[0].split()[3:]
        aac_pts = [
            pt
            for pt in local_pts
            if any(
                line.lower().startswith("a=rtpmap:" + pt + " mpeg4-generic/")
                for line in local
            )
        ]
        if not aac_pts:
            continue
        if (
            not remote_pts
            or len(set(remote_pts)) != len(remote_pts)
            or not set(remote_pts) <= set(local_pts)
        ):
            raise CompatibilityRefused("COMPAT_AUDIO_PT_NOT_OFFERED")
        groups = values(received[0], "a=group:BUNDLE ")
        mids = values(local, "a=mid:")
        if len(groups) != 1 or len(mids) != 1 or mids[0] not in groups[0].split():
            raise CompatibilityRefused("COMPAT_TARGET_NOT_BUNDLED")
        for pt in remote_pts:
            if pt not in aac_pts:
                raise CompatibilityRefused("COMPAT_AAC_MAPPING_UNPROVEN")
            # Observed camera defect: the offered AAC fmtp is echoed under
            # rtpmap, leaving no encoding map. Recognize ONLY the byte-exact
            # parameters from our own same-PT offer, never arbitrary malformed
            # maps. Ordinary explicit fmtp/rate/channel conflicts still refuse.
            map_prefix, fmtp_prefix = "a=rtpmap:" + pt + " ", "a=fmtp:" + pt + " "
            remote_maps = values(remote, map_prefix)
            local_fmtp = values(local, fmtp_prefix)
            if (
                len(remote_maps) == 1
                and len(local_fmtp) == 1
                and remote_maps[0] == local_fmtp[0]
            ):
                remote.remove(map_prefix + remote_maps[0])
                report.setdefault("mislabelled_aac_fmtp_indexes", []).append(index)
            for attr in ("rtpmap", "fmtp"):
                prefix = "a=" + attr + ":" + pt + " "
                ours, theirs = values(local, prefix), values(remote, prefix)
                if len(ours) != 1 or len(theirs) > 1:
                    raise CompatibilityRefused("COMPAT_CODEC_MAPPING_UNPROVEN")

                def canonical(value):
                    if attr == "rtpmap":
                        # RFC 8866: encoding names are case-insensitive and an
                        # omitted encoding-parameters channel count defaults to 1.
                        # Compare semantics, never override a real rate/channel conflict.
                        fields = value.strip().lower().split("/")
                        if len(fields) not in (2, 3) or not all(
                            x.isascii() and x.isdigit() for x in fields[1:]
                        ):
                            raise CompatibilityRefused("COMPAT_CODEC_MAPPING_UNPROVEN")
                        return (
                            fields[0],
                            int(fields[1]),
                            int(fields[2]) if len(fields) == 3 else 1,
                        )
                    return dict(
                        part.strip().lower().split("=", 1) for part in value.split(";")
                    )

                if theirs and canonical(theirs[0]) != canonical(ours[0]):
                    raise CompatibilityRefused("COMPAT_CODEC_CONFLICT")
                if not theirs:
                    remote.append(prefix + ours[0])
                    report["derived_codec_attributes"].append(
                        {"index": index, "pt": int(pt), "attribute": attr}
                    )
    # SDP direction inherits session scope; when absent in both scopes RFC 8866
    # specifies sendrecv. aiortc leaves it None, preventing sender startup.
    # Materialize only these defined semantics, never copy the local offer.
    session_directions = [line for line in received[0] if line in directions]
    if len(session_directions) > 1:
        raise CompatibilityRefused("COMPAT_DIRECTION_CONFLICT")
    for index, section in enumerate(received[1:]):
        if not section[0].startswith(("m=audio ", "m=video ")):
            continue
        selected = [line for line in section if line in directions]
        if len(selected) > 1:
            raise CompatibilityRefused("COMPAT_DIRECTION_CONFLICT")
        if not selected:
            section.append(
                session_directions[0] if session_directions else "a=sendrecv"
            )
            report["defaulted_direction_indexes"].append(index)
    if len(offered) != len(received):
        raise CompatibilityRefused("COMPAT_MEDIA_MAPPING_UNPROVEN")
    missing = any(
        not values(section, "a=mid:")
        or not values(section + received[0], "a=ice-ufrag:")
        or not values(section + received[0], "a=ice-pwd:")
        or not values(section + received[0], "a=fingerprint:")
        or not values(section + received[0], "a=setup:")
        for section in received[1:]
        if section[0].split()[1] != "0"
    )
    if not missing:
        if report["defaulted_direction_indexes"] or report["derived_codec_attributes"]:
            report["status"] = "NORMALIZED_SDP_DEFAULTS_AND_OFFER_CODECS"
            return "\r\n".join(
                line for section in received for line in section
            ) + "\r\n", report
        return answer, report
    groups = values(received[0], "a=group:BUNDLE ")
    if len(groups) != 1:
        raise CompatibilityRefused("COMPAT_BUNDLE_NOT_EXPLICIT")
    bundle = groups[0].split()
    if len(bundle) != len(set(bundle)):
        raise CompatibilityRefused("COMPAT_DUPLICATE_BUNDLE_MID")
    members = []
    for index, (local, remote) in enumerate(zip(offered[1:], received[1:])):
        if local[0].split()[0] != remote[0].split()[0]:
            raise CompatibilityRefused("COMPAT_MEDIA_MAPPING_UNPROVEN")
        mids = values(local, "a=mid:")
        actual = values(remote, "a=mid:")
        if len(mids) != 1 or len(actual) > 1 or (actual and actual != mids):
            raise CompatibilityRefused("COMPAT_MEDIA_MAPPING_UNPROVEN")
        if mids[0] not in bundle:
            # Never repair a media section outside the selected remote group.
            if not actual or not all(
                values(remote + received[0], p)
                for p in ("a=ice-ufrag:", "a=ice-pwd:", "a=fingerprint:", "a=setup:")
            ):
                raise CompatibilityRefused("COMPAT_TARGET_NOT_BUNDLED")
            continue
        if remote[0].split()[1] == "0":
            raise CompatibilityRefused("COMPAT_REJECTED_BUNDLE_MEMBER")
        members.append((index, local, remote, mids[0]))
    if len(members) != len(bundle):
        raise CompatibilityRefused("COMPAT_UNKNOWN_BUNDLE_MEMBER")
    prefixes = ("a=ice-ufrag:", "a=ice-pwd:", "a=fingerprint:", "a=setup:")
    transport = {}
    for prefix in prefixes:
        candidates = [
            tuple(values(remote, prefix) or values(received[0], prefix))
            for _, _, remote, _ in members
        ]
        distinct = {v for v in candidates if v}
        if len(distinct) != 1:
            raise CompatibilityRefused("COMPAT_BUNDLE_TRANSPORT_CONFLICT_OR_ABSENT")
        selected = next(iter(distinct))
        if any(not value for value in selected):
            raise CompatibilityRefused("COMPAT_EMPTY_TRANSPORT")
        transport[prefix] = selected
    if transport["a=setup:"] not in (("active",), ("passive",)):
        raise CompatibilityRefused("COMPAT_DTLS_ROLE_INVALID")
    complete = [
        index
        for index, _, remote, _ in members
        if all(values(remote, p) or values(received[0], p) for p in prefixes)
    ]
    if not complete:
        raise CompatibilityRefused("COMPAT_NO_COMPLETE_BUNDLE_TRANSPORT")
    # BUNDLE negotiates one RTP transport, so its RTP members must use rtcp-mux.
    # Derive this only when explicitly offered by each target and selected by
    # another RTP member on that actual bundled transport (never from SCTP).
    mux_selected = any(
        "a=rtcp-mux" in remote
        for _, _, remote, _ in members
        if remote[0].startswith(("m=audio ", "m=video "))
    )
    for index, local, remote, mid in members:
        if not values(remote, "a=mid:"):
            remote.append("a=mid:" + mid)
            report["derived_mid_indexes"].append(index)
        derived = False
        for prefix in prefixes:
            if not values(remote, prefix) and not values(received[0], prefix):
                remote.extend(prefix + value for value in transport[prefix])
                derived = True
        if derived:
            report["derived_transport_indexes"].append(index)
        if (
            remote[0].startswith(("m=audio ", "m=video "))
            and "a=rtcp-mux" not in remote
        ):
            if not mux_selected or "a=rtcp-mux" not in local:
                raise CompatibilityRefused("COMPAT_RTCP_MUX_UNPROVEN")
            remote.append("a=rtcp-mux")
            report["derived_mux_indexes"].append(index)
    report.update(
        status="NORMALIZED_EXPLICIT_BUNDLE", complete_transport_indexes=complete
    )
    return "\r\n".join(
        line for section in received for line in section
    ) + "\r\n", report
