
from django.shortcuts import render


def home(request):
    return render(request, 'home.html')


def login_view(request):
    return render(request, 'auth/login.html')


def register_view(request):
    return render(request, 'auth/register.html')

def about_us_view(request):
    return render(request, 'about_us.html')

def materials_view(request):
    return render(request, 'materials.html')

def how_it_works_view(request):
    return render(request, 'how_it_works.html')

def faq_view(request):
    return render(request, 'faq.html')

def contact_view(request):
    return render(request, 'contact.html')