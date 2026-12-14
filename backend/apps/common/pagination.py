"""Bounded pagination configuration for list endpoints."""

from rest_framework.pagination import PageNumberPagination


class SafePageNumberPagination(PageNumberPagination):
    page_size = 25
    page_size_query_param = "page_size"
    max_page_size = 50
