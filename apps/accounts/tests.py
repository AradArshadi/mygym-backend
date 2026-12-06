from django.test import TestCase
from django.urls import reverse


class RegistrationRedirectTests(TestCase):
    def signup(self, username, next_url):
        return self.client.post(
            reverse('register'), {
                'username': username, 'email': f'{username}@example.com', 'role': 'CUSTOMER',
                'password1': 'Test-only-Password-727!', 'password2': 'Test-only-Password-727!',
            }, query_params={'next': next_url},
        )

    def test_registration_rejects_external_and_protocol_relative_urls(self):
        for index, value in enumerate(('https://example.net/', '//example.net/', '/\\example.net/', 'invalid-route')):
            with self.subTest(value=value):
                result = self.signup(f'test_redirect_{index}', value)
                self.assertRedirects(result, reverse('fitness_home'), fetch_redirect_response=False)
                self.client.logout()

    def test_registration_preserves_internal_next_url(self):
        result = self.signup('test_internal_redirect', '/explore/?q=tabriz')
        self.assertRedirects(result, '/explore/?q=tabriz', fetch_redirect_response=False)
