package com.jarvis.companion.revenue

import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.link.NotificationScope

/** A history record is display data, not authority. Unbound legacy records are never relabeled. */
object ApprovalHistoryBinding {
    fun key(supervisor: NotificationScope?, link: NotificationScope?): String? {
        require(supervisor == null || supervisor.source == NotificationPolicy.SUPERVISOR)
        require(link == null || link.source == NotificationPolicy.LINK)
        if (supervisor == null && link == null) return null
        return "records.v2." + NotificationPolicy.digest(
            "supervisor:${supervisor?.binding.orEmpty()}|link:${link?.binding.orEmpty()}",
        )
    }
}
