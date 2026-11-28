"""Trigger the video-processing watchdog from normal site traffic."""

import logging

logger = logging.getLogger(__name__)


class VideoProcessingWatchdogMiddleware:
    """Run the throttled video-processing recovery scan after requests."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        path = request.path
        try:
            from posts.services.video_processing_recovery import (
                SKIP_PREFIXES,
                maybe_recover_video_processing,
            )

            if path.startswith(SKIP_PREFIXES):
                return response
            maybe_recover_video_processing()
        except Exception:
            logger.exception('video watchdog middleware failed')
        return response
